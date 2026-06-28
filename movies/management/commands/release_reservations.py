"""
Management command: release_reservations

Usage:
    python manage.py release_reservations [--all] [--seat-id SEAT_ID] [--dry-run]

This command provides manual and cron-based control over seat reservations.

Use cases
---------
1. After a server outage — run immediately to release any stale reservations
   that the background scheduler missed.
2. As a scheduled task (e.g. cron every 5 minutes) as a belt-and-suspenders
   complement to the in-process scheduler.
3. To inspect the current reservation state without releasing anything (--dry-run).
4. Emergency: force-release a specific seat with --seat-id.

Note: The background scheduler (started from apps.py) handles routine cleanup
every 30 seconds during normal operation. This command is the operational
fallback for abnormal situations.
"""
import logging
from django.core.management.base import BaseCommand
from django.utils import timezone
from movies.models import SeatReservation
from movies.reservation_service import release_expired_reservations

logger = logging.getLogger('reservation_service')


class Command(BaseCommand):
    help = 'Release expired (or all) seat reservations.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--all',
            action='store_true',
            default=False,
            help='Release ALL active reservations, not just expired ones.',
        )
        parser.add_argument(
            '--seat-id',
            type=int,
            default=None,
            help='Release reservation for a specific seat ID.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='Show what would be released without actually deleting.',
        )

    def handle(self, *args, **options):
        dry_run  = options['dry_run']
        force_all = options['all']
        seat_id  = options['seat_id']
        now      = timezone.now()

        # ── Scope the query ────────────────────────────────────────────
        if seat_id:
            qs = SeatReservation.objects.filter(seat_id=seat_id)
        elif force_all:
            qs = SeatReservation.objects.all()
        else:
            qs = SeatReservation.objects.filter(expires_at__lte=now)

        total = qs.count()

        if total == 0:
            self.stdout.write(self.style.SUCCESS('No reservations to release.'))
            return

        label = 'ALL' if force_all else ('seat=' + str(seat_id) if seat_id else 'EXPIRED')
        self.stdout.write(
            self.style.WARNING(f'Found {total} reservation(s) matching [{label}].')
        )

        if dry_run:
            self.stdout.write(self.style.NOTICE('[DRY RUN] — nothing will be deleted.\n'))
            for r in qs.select_related('seat', 'user'):
                expired = '⏰ EXPIRED' if r.expires_at <= now else f'expires {r.expires_at:%H:%M:%S}'
                self.stdout.write(
                    f'  • Seat {r.seat.seat_number} (id={r.seat_id}) '
                    f'| user={r.user.username} | {expired}'
                )
            return

        deleted, _ = qs.delete()
        self.stdout.write(
            self.style.SUCCESS(f'✔ Released {deleted} reservation(s).')
        )
        logger.info('release_reservations command: released %d reservation(s) [%s]', deleted, label)
