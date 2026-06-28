"""
Management command: seed_analytics

Seeds the database with 50,000+ realistic bookings and payment orders
to prove that the analytics queries perform well at scale.

Usage:
    python manage.py seed_analytics [--bookings 50000] [--clear]

Strategy
--------
- Uses bulk_create() with batch_size=500 so we never hold 50k objects
  in memory at once. Each batch is a single INSERT statement.
- Random timestamps distributed across the last 365 days to populate
  all analytics time-series charts.
- Creates or reuses one test movie and theater to avoid FK constraint issues
  on existing data.
- After seeding, calls cache.invalidate_all() so the next dashboard request
  recomputes fresh analytics against the new data.
"""
import random
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from movies.models import Booking, Movie, PaymentOrder, Seat, Theater
from movies.reservation_service import release_expired_reservations
from analytics import cache_service as cache


class Command(BaseCommand):
    help = 'Seed 50,000+ bookings for analytics performance testing.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--bookings', type=int, default=50000,
            help='Number of Booking rows to create (default: 50000).',
        )
        parser.add_argument(
            '--clear', action='store_true', default=False,
            help='Delete all existing seeded data before inserting.',
        )

    def handle(self, *args, **options):
        target    = options['bookings']
        do_clear  = options['clear']
        batch_sz  = 500
        now       = timezone.now()

        self.stdout.write(self.style.MIGRATE_HEADING(
            f'\nSeeding {target:,} bookings for analytics testing...\n'
        ))

        # ── Optional clear ────────────────────────────────────────────
        if do_clear:
            self.stdout.write('  Clearing existing seed data...')
            Booking.objects.filter(user__username='__seed_user__').delete()
            PaymentOrder.objects.filter(
                razorpay_order_id__startswith='seed_'
            ).delete()
            self.stdout.write(self.style.SUCCESS('  Cleared.\n'))

        # ── Ensure seed fixtures exist ────────────────────────────────
        from django.contrib.auth.models import User
        seed_user, _ = User.objects.get_or_create(
            username='__seed_user__',
            defaults={'email': 'seed@example.com'},
        )

        # Create 5 movies across genres for realistic distribution
        genres    = ['Action', 'Comedy', 'Drama', 'Thriller', 'Romance']
        movies    = []
        for i, genre in enumerate(genres):
            m, _ = Movie.objects.get_or_create(
                name=f'__seed_movie_{i}__',
                defaults={
                    'image': 'movies/seed.jpg',
                    'rating': round(random.uniform(5.0, 9.5), 1),
                    'cast': 'Seed Actor A, Seed Actor B',
                    'genre': genre,
                    'language': random.choice(['Hindi', 'English', 'Tamil']),
                },
            )
            movies.append(m)

        # Create 3 theaters per movie
        theaters = []
        for movie in movies:
            for j in range(3):
                t, _ = Theater.objects.get_or_create(
                    name=f'__seed_theater_{movie.id}_{j}__',
                    movie=movie,
                    defaults={'time': now + timedelta(days=j+1)},
                )
                theaters.append(t)

        # Create 20 seats per theater (if not already present)
        for theater in theaters:
            existing = Seat.objects.filter(theater=theater).count()
            if existing < 20:
                Seat.objects.bulk_create([
                    Seat(theater=theater, seat_number=f'S{k}', is_booked=False)
                    for k in range(existing, 20)
                ], ignore_conflicts=True)

        all_seats = list(Seat.objects.filter(theater__in=theaters))
        if not all_seats:
            self.stdout.write(self.style.ERROR('No seats found — aborting.'))
            return

        # ── Bulk-create Bookings ──────────────────────────────────────
        self.stdout.write('  Creating Booking rows...')
        created = 0
        batch   = []

        for i in range(target):
            # Random timestamp in last 365 days with realistic hour bias
            # (more bookings 10 AM–10 PM — peaks at 7–9 PM)
            days_ago = random.randint(0, 364)
            hour_weights = [1]*6 + [3]*4 + [6]*4 + [8]*4 + [10]*4 + [8]*2
            hour = random.choices(range(24), weights=hour_weights)[0]
            minute = random.randint(0, 59)
            ts = now - timedelta(days=days_ago, hours=now.hour - hour,
                                 minutes=now.minute - minute)

            seat = random.choice(all_seats)
            batch.append(Booking(
                user=seed_user,
                seat=seat,
                movie=seat.theater.movie,
                theater=seat.theater,
                booked_at=ts,
            ))

            if len(batch) >= batch_sz:
                Booking.objects.bulk_create(batch, ignore_conflicts=True)
                created += len(batch)
                batch = []
                if created % 5000 == 0:
                    self.stdout.write(f'    {created:,} / {target:,} created...')

        if batch:
            Booking.objects.bulk_create(batch, ignore_conflicts=True)
            created += len(batch)

        self.stdout.write(self.style.SUCCESS(f'  Bookings created: {created:,}'))

        # ── Bulk-create PaymentOrders (for revenue / cancellation stats) ──
        self.stdout.write('  Creating PaymentOrder rows...')
        import uuid
        statuses = [
            PaymentOrder.STATUS_PAID,
            PaymentOrder.STATUS_PAID,
            PaymentOrder.STATUS_PAID,   # weight toward PAID
            PaymentOrder.STATUS_CANCELLED,
            PaymentOrder.STATUS_FAILED,
            PaymentOrder.STATUS_EXPIRED,
        ]
        po_batch = []
        po_count = target // 10   # 10% of bookings get a payment order
        for i in range(po_count):
            days_ago = random.randint(0, 364)
            ts = now - timedelta(days=days_ago)
            status = random.choice(statuses)
            idem   = uuid.uuid4()
            theater = random.choice(theaters)
            paid_at = ts if status == PaymentOrder.STATUS_PAID else None
            po_batch.append(PaymentOrder(
                user=seed_user,
                theater=theater,
                seat_ids=[random.randint(1, 20)],
                amount_paise=19900 * random.randint(1, 4),
                status=status,
                idempotency_key=idem,
                razorpay_order_id=f'seed_{idem.hex[:20]}',
                created_at=ts,
                paid_at=paid_at,
                expires_at=ts + timedelta(minutes=15),
            ))
            if len(po_batch) >= batch_sz:
                PaymentOrder.objects.bulk_create(po_batch, ignore_conflicts=True)
                po_batch = []
        if po_batch:
            PaymentOrder.objects.bulk_create(po_batch, ignore_conflicts=True)

        self.stdout.write(self.style.SUCCESS(f'  PaymentOrders created: {po_count:,}'))

        # ── Invalidate analytics cache so next request is fresh ───────
        cache.invalidate_all()
        self.stdout.write(self.style.SUCCESS('  Analytics cache invalidated.'))

        total_bookings = Booking.objects.count()
        self.stdout.write(self.style.SUCCESS(
            f'\nDone! Total bookings in DB: {total_bookings:,}'
        ))
        self.stdout.write(
            '  Run: python manage.py runserver\n'
            '  Visit: http://127.0.0.1:8000/analytics/\n'
            '  (login as superuser first)\n'
        )
