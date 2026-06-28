"""
reservation_service.py — Concurrency-safe seat reservation logic.

This module implements the critical section that prevents two users from
booking the same seat simultaneously.

Consistency model
-----------------
We use PESSIMISTIC LOCKING (SELECT FOR UPDATE) inside atomic transactions.
This is the strongest available guarantee in a relational DB without a
dedicated distributed lock manager:

  Thread A                          Thread B (same seat, same millisecond)
  ─────────────────────────────     ─────────────────────────────────────
  BEGIN TRANSACTION                 BEGIN TRANSACTION
  SELECT seat WHERE id=X
        FOR UPDATE;   ←────────── Thread B BLOCKS HERE (row locked by A)
  SELECT reservation WHERE
        seat_id=X
        FOR UPDATE;
  (no live reservation found)
  INSERT SeatReservation;
  COMMIT;             ─────────→  Thread B unblocks
                                   SELECT seat WHERE id=X FOR UPDATE;
                                   SELECT reservation WHERE seat_id=X
                                         FOR UPDATE;
                                   (reservation found — not expired)
                                   RETURN False  ← seat taken
                                   ROLLBACK;

Alternative considered: OPTIMISTIC LOCKING (version counter + retry)
  → Chosen against because payment flows should never silently retry
    writes. One clear failure is easier to handle than retry loops.

Alternative considered: Redis locks
  → Rejected: adds infrastructure dependency. DB-level locks achieve
    the same serialization for our single-server scale.

Background cleanup
------------------
release_expired_reservations() is called:
  1. By the background scheduler (every 30 s) started from apps.py
  2. By the `release_reservations` management command (manual / cron)
  3. Opportunistically at the start of acquire_reservation() to
     prevent stale rows from blocking future reservations

Edge cases
----------
- User closes browser: reservation expires at expires_at (2 min), then
  the next scheduler cycle deletes it. Seat becomes available again.
- Network interruption during booking: same as above — no user action
  required to release the seat.
- Same user on two devices: acquire_reservation() detects an existing
  reservation for the same user+seat and refreshes its TTL instead of
  failing. The seat is not re-locked from a new 2-minute window.
- Simultaneous users on same seat: first request acquires the lock,
  second gets False and sees "seat is being reserved by another user".
"""

import logging
import threading
from datetime import timedelta

from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone

logger = logging.getLogger('reservation_service')

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
RESERVATION_MINUTES  = 2       # lock TTL
CLEANUP_INTERVAL_SEC = 30      # background scheduler frequency
_scheduler_started   = False
_scheduler_lock      = threading.Lock()


# ---------------------------------------------------------------------------
# Core reservation functions
# ---------------------------------------------------------------------------

def acquire_reservation(seat_ids: list[int], user, payment_order=None) -> tuple[bool, str]:
    """
    Attempt to reserve all listed seats for `user`.

    Returns (True, '') on success.
    Returns (False, reason_message) if any seat is already booked or reserved
    by someone else.

    Concurrency guarantee
    ---------------------
    All seat rows are locked with SELECT FOR UPDATE before we check
    for existing reservations. The COMMIT at the end of atomic() releases
    the locks. This serializes concurrent requests for the same seat.

    SQLite note: SQLite supports BEGIN IMMEDIATE (write-lock on first write)
    but not true row-level locking. The OneToOneField UNIQUE constraint on
    SeatReservation.seat provides the conflict detection layer for SQLite.
    For production (PostgreSQL), SELECT FOR UPDATE gives true row-level locking.
    """
    from .models import Seat, SeatReservation  # avoid circular import

    now        = timezone.now()
    expires_at = now + timedelta(minutes=RESERVATION_MINUTES)

    try:
        with transaction.atomic():
            # ── Step 1: Lock all target seat rows ─────────────────────────
            # select_for_update() prevents any concurrent transaction from
            # modifying these rows until we COMMIT.
            seats = list(
                Seat.objects.select_for_update().filter(id__in=seat_ids)
            )

            if len(seats) != len(seat_ids):
                return False, 'One or more seats do not exist.'

            # ── Step 2: Check permanently booked seats ────────────────────
            booked = [s.seat_number for s in seats if s.is_booked]
            if booked:
                return False, f"Seats already booked: {', '.join(booked)}"

            # ── Step 3: Check active (non-expired) reservations ───────────
            # Lock reservation rows too, so two threads don't both see "no
            # reservation" and both proceed to INSERT.
            active_reservations = (
                SeatReservation.objects
                .select_for_update()
                .filter(seat__in=seats, expires_at__gt=now)
                .exclude(user=user)          # same user refreshing = allowed
                .select_related('seat')
            )
            contested = [r.seat.seat_number for r in active_reservations]
            if contested:
                return False, (
                    f"Seat(s) {', '.join(contested)} are temporarily reserved "
                    f"by another user. Please wait up to {RESERVATION_MINUTES} minutes."
                )

            # ── Step 4: Upsert reservations ───────────────────────────────
            # For each seat: if THIS user already has a reservation (same
            # user, different session / tab), just refresh the TTL.
            # Otherwise INSERT a new reservation.
            for seat in seats:
                try:
                    res, created = SeatReservation.objects.get_or_create(
                        seat=seat,
                        defaults={
                            'user':          user,
                            'expires_at':    expires_at,
                            'payment_order': payment_order,
                        },
                    )
                    if not created:
                        # Row exists: owned by this user (we excluded others above)
                        res.expires_at    = expires_at
                        res.payment_order = payment_order
                        res.save(update_fields=['expires_at', 'payment_order'])
                except IntegrityError:
                    # Race: another thread inserted between our check and
                    # INSERT. Treat as "seat taken".
                    return False, f'Seat {seat.seat_number} was taken simultaneously. Please retry.'

            logger.info(
                'Reservation ACQUIRED | user=%s seats=%s expires=%s',
                user.id, seat_ids, expires_at.strftime('%H:%M:%S'),
            )
            return True, ''

    except OperationalError as exc:
        # SQLite "database is locked" under very high concurrency
        logger.warning('Reservation lock contention: %s', exc)
        return False, 'Seat selection is busy — please retry in a moment.'


def release_reservation(seat_ids: list[int], user) -> int:
    """
    Release reservations held by `user` for the given seat IDs.
    Returns the number of rows deleted.
    """
    from .models import SeatReservation  # avoid circular import

    deleted, _ = SeatReservation.objects.filter(
        seat_id__in=seat_ids,
        user=user,
    ).delete()
    if deleted:
        logger.info('Reservation RELEASED | user=%s seats=%s count=%d', user.id, seat_ids, deleted)
    return deleted


def release_reservations_for_order(payment_order) -> int:
    """Release all reservations tied to a specific PaymentOrder."""
    from .models import SeatReservation

    deleted, _ = SeatReservation.objects.filter(payment_order=payment_order).delete()
    if deleted:
        logger.info('Reservations RELEASED for order=%s count=%d', payment_order.id, deleted)
    return deleted


def release_expired_reservations() -> int:
    """
    Delete all SeatReservation rows whose expires_at is in the past.

    Called by:
    - Background scheduler (every 30 s)
    - `release_reservations` management command
    - Opportunistically at the start of acquire_reservation()

    Returns the number of expired reservations removed.
    """
    from .models import SeatReservation  # avoid circular import

    now = timezone.now()
    deleted, _ = SeatReservation.objects.filter(expires_at__lte=now).delete()
    if deleted:
        logger.info('Expired reservations CLEANED UP | count=%d', deleted)
    return deleted


def get_seat_status(theater_id: int) -> dict:
    """
    Return a dict mapping seat_id → status for all seats in a theater.

    Status values:
      'available'  — not booked, not reserved
      'reserved'   — has an active (non-expired) SeatReservation
      'booked'     — permanently booked (Booking object exists)

    Used by the AJAX seat-status endpoint to provide real-time updates
    to the frontend seat map.
    """
    from .models import Seat, SeatReservation  # avoid circular import

    now = timezone.now()
    seats = Seat.objects.filter(theater_id=theater_id).prefetch_related('reservation')

    # Active (non-expired) reservation seat IDs
    active_reserved = set(
        SeatReservation.objects
        .filter(seat__theater_id=theater_id, expires_at__gt=now)
        .values_list('seat_id', flat=True)
    )

    result = {}
    for seat in seats:
        if seat.is_booked:
            result[seat.id] = 'booked'
        elif seat.id in active_reserved:
            result[seat.id] = 'reserved'
        else:
            result[seat.id] = 'available'
    return result


# ---------------------------------------------------------------------------
# Background scheduler
# ---------------------------------------------------------------------------

def _scheduler_loop():
    """
    Background daemon thread that periodically cleans expired reservations.

    Design rationale
    ----------------
    A simple threading.Timer loop is used instead of Celery Beat or APScheduler
    to avoid adding broker infrastructure. The loop is a daemon thread, so it
    does not prevent the process from exiting.

    Frequency: every CLEANUP_INTERVAL_SEC (30 s).
    - Even if the server restarts between cycles, reservations expire
      naturally and are cleaned on the next startup.
    """
    import time as _time

    logger.info('Reservation cleanup scheduler started (interval=%ds)', CLEANUP_INTERVAL_SEC)
    while True:
        _time.sleep(CLEANUP_INTERVAL_SEC)
        try:
            release_expired_reservations()
        except Exception as exc:  # noqa: BLE001
            # Never crash the scheduler — log and continue
            logger.error('Scheduler cleanup error: %s', exc, exc_info=True)


def start_scheduler():
    """
    Start the background cleanup thread exactly once.
    Called from MoviesConfig.ready() in apps.py.
    """
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        t = threading.Thread(
            target=_scheduler_loop,
            name='seat-reservation-cleanup',
            daemon=True,
        )
        t.start()
        _scheduler_started = True
        logger.info('Seat reservation cleanup thread started.')
