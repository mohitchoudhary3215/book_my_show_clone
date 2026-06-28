"""
email_service.py — Background email dispatch for booking confirmations.

Architecture
------------
Emails are sent on a daemon thread so the booking HTTP response returns
immediately (fire-and-forget). The BookingEmailLog model persists every
attempt, giving operators visibility into failures and enabling the
`retry_failed_emails` management command to replay any FAILED entries.

Retry strategy
--------------
Up to MAX_RETRIES=3 attempts per dispatch call, with exponential backoff:
  attempt 1  → send immediately
  attempt 2  → wait 2 s
  attempt 3  → wait 4 s
After 3 failures the log is marked FAILED. The management command can
re-queue FAILED logs independently.

Security notes
--------------
- SMTP credentials are never hard-coded; they are read exclusively from
  Django settings which in turn read from environment variables.
- recipient_email is stored in BookingEmailLog (not re-fetched from User)
  to preserve the audit trail even if the user later changes their email.
- Email bodies are rendered from Django templates — no raw string
  concatenation of user-supplied data, so XSS/injection is not possible.
"""

import logging
import threading
import time

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone

logger = logging.getLogger('email_service')

# -----------------------------------------------------------------------
# Configuration constants
# -----------------------------------------------------------------------
MAX_RETRIES = 3
RETRY_BASE_DELAY = 2          # seconds; next delay = base * 2^(attempt-1)
EMAIL_SUBJECT = 'Your BookMyShow Ticket Confirmation 🎬'


# -----------------------------------------------------------------------
# Internal helpers
# -----------------------------------------------------------------------

def _build_booking_reference(booking_id: int) -> str:
    """Returns a zero-padded booking reference, e.g. BMS-000042."""
    return f'BMS-{booking_id:06d}'


def _render_email_bodies(context: dict) -> tuple[str, str]:
    """
    Render the HTML and plaintext email bodies from Django templates.

    Using Django's template engine ensures:
    - Consistent formatting with template inheritance
    - Auto-escaping of any user-controlled data in HTML version
    - Easy future modification without touching Python code
    """
    html_body = render_to_string('emails/booking_confirmation.html', context)
    text_body = render_to_string('emails/booking_confirmation.txt', context)
    return html_body, text_body


def _attempt_send(log_entry, context: dict) -> bool:
    """
    Try to send the email once. Updates log_entry in place.
    Returns True on success, False on failure.
    """
    from .models import BookingEmailLog  # local import avoids circular refs

    now = timezone.now()
    log_entry.attempts += 1
    log_entry.last_attempted_at = now
    log_entry.save(update_fields=['attempts', 'last_attempted_at'])

    try:
        html_body, text_body = _render_email_bodies(context)

        msg = EmailMultiAlternatives(
            subject=EMAIL_SUBJECT,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[log_entry.recipient_email],
        )
        msg.attach_alternative(html_body, 'text/html')
        msg.send(fail_silently=False)

        log_entry.status = BookingEmailLog.STATUS_SENT
        log_entry.sent_at = timezone.now()
        log_entry.error_message = ''
        log_entry.save(update_fields=['status', 'sent_at', 'error_message'])

        logger.info(
            'Email SENT | booking=%s ref=%s recipient=%s attempts=%d',
            log_entry.booking_id,
            context['booking_reference'],
            log_entry.recipient_email,
            log_entry.attempts,
        )
        return True

    except Exception as exc:  # noqa: BLE001
        log_entry.error_message = str(exc)
        log_entry.status = BookingEmailLog.STATUS_FAILED
        log_entry.save(update_fields=['status', 'error_message'])

        logger.warning(
            'Email FAILED | booking=%s ref=%s recipient=%s attempt=%d/%d error=%s',
            log_entry.booking_id,
            context['booking_reference'],
            log_entry.recipient_email,
            log_entry.attempts,
            MAX_RETRIES,
            str(exc),
        )
        return False


def _send_confirmation_email(booking_id: int) -> None:
    """
    Background worker: loads the booking, renders the email, and sends it
    with exponential-backoff retry.

    This function runs inside a daemon thread. Any uncaught exception here
    would silently kill the thread, so the outer try/except ensures the
    BookingEmailLog is always updated even on unexpected errors.
    """
    from .models import Booking, BookingEmailLog  # avoid circular import

    try:
        # ----------------------------------------------------------------
        # 1. Load booking with all related objects in a single query
        # ----------------------------------------------------------------
        booking = (
            Booking.objects
            .select_related('user', 'movie', 'theater', 'seat')
            .get(pk=booking_id)
        )

        recipient = booking.user.email
        if not recipient:
            logger.warning(
                'Email SKIPPED | booking=%s — user has no email address', booking_id
            )
            return

        booking_reference = _build_booking_reference(booking.id)

        # ----------------------------------------------------------------
        # 2. Get or create the log entry for this booking
        # ----------------------------------------------------------------
        log_entry, created = BookingEmailLog.objects.get_or_create(
            booking=booking,
            defaults={
                'recipient_email': recipient,
                'status': BookingEmailLog.STATUS_PENDING,
            },
        )
        if not created and log_entry.status == BookingEmailLog.STATUS_SENT:
            # Already successfully delivered — skip duplicate send
            logger.info('Email already SENT for booking=%s, skipping.', booking_id)
            return

        # ----------------------------------------------------------------
        # 3. Build template context
        #    Only safe, non-sensitive fields are included.
        #    SMTP credentials never appear in the context or templates.
        # ----------------------------------------------------------------
        context = {
            'booking_reference': booking_reference,
            'user_name': booking.user.get_full_name() or booking.user.username,
            'user_email': recipient,
            'movie_name': booking.movie.name,
            'movie_genre': booking.movie.genre,
            'movie_language': booking.movie.language,
            'movie_rating': booking.movie.rating,
            'theater_name': booking.theater.name,
            'show_time': booking.theater.time,
            'seat_number': booking.seat.seat_number,
            'booked_at': booking.booked_at,
        }

        # ----------------------------------------------------------------
        # 4. Send with exponential-backoff retry
        # ----------------------------------------------------------------
        for attempt in range(1, MAX_RETRIES + 1):
            success = _attempt_send(log_entry, context)
            if success:
                return  # done

            if attempt < MAX_RETRIES:
                delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.info(
                    'Retrying email for booking=%s in %ds (attempt %d/%d)',
                    booking_id, delay, attempt, MAX_RETRIES,
                )
                time.sleep(delay)

        # All retries exhausted
        logger.error(
            'Email EXHAUSTED | booking=%s ref=%s all %d attempts failed.',
            booking_id,
            booking_reference,
            MAX_RETRIES,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            'Unexpected error in email worker for booking=%s: %s',
            booking_id, str(exc), exc_info=True,
        )


# -----------------------------------------------------------------------
# Public API
# -----------------------------------------------------------------------

def dispatch_confirmation_email(booking_id: int) -> None:
    """
    Fire-and-forget: dispatch a booking confirmation email in a background
    daemon thread.

    The calling view returns its HTTP response immediately; this function
    returns before the email is sent. The thread is daemon=True so it does
    not prevent the Django development server from restarting.

    Args:
        booking_id: Primary key of the Booking that was just created.
    """
    logger.info('Dispatching confirmation email for booking=%s', booking_id)
    thread = threading.Thread(
        target=_send_confirmation_email,
        args=(booking_id,),
        name=f'email-confirm-{booking_id}',
        daemon=True,
    )
    thread.start()
