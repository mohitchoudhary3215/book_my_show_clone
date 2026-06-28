"""
Management command: retry_failed_emails

Usage:
    python manage.py retry_failed_emails [--dry-run]

Finds all BookingEmailLog rows with status=FAILED and attempts < MAX_RETRIES,
then re-dispatches each one through the normal email_service pipeline.

When to run
-----------
- After fixing an SMTP outage
- As a scheduled cron job (e.g. every 30 minutes)
- On each new deployment as a post-deploy hook

This fulfils the requirement for retry logic and monitoring of failed
email deliveries without needing an external task broker.
"""
import logging

from django.core.management.base import BaseCommand

from movies.email_service import MAX_RETRIES, dispatch_confirmation_email
from movies.models import BookingEmailLog

logger = logging.getLogger('email_service')


class Command(BaseCommand):
    help = (
        'Re-dispatch confirmation emails for all bookings whose email '
        'delivery previously failed and still has retry attempts remaining.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            default=False,
            help='List eligible bookings without actually sending emails.',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']

        # Query FAILED logs that still have retry budget left
        eligible = BookingEmailLog.objects.filter(
            status=BookingEmailLog.STATUS_FAILED,
            attempts__lt=MAX_RETRIES,
        ).select_related('booking')

        total = eligible.count()

        if total == 0:
            self.stdout.write(self.style.SUCCESS('No failed emails to retry.'))
            return

        self.stdout.write(
            self.style.WARNING(f'Found {total} failed email(s) eligible for retry.')
        )

        if dry_run:
            self.stdout.write(self.style.NOTICE('[DRY RUN] — no emails will be sent.\n'))
            for log in eligible:
                self.stdout.write(
                    f'  • Booking #{log.booking_id} | {log.recipient_email} '
                    f'| attempts={log.attempts}'
                )
            return

        retried = 0
        for log in eligible:
            booking_id = log.booking_id
            self.stdout.write(
                f'  → Retrying email for booking #{booking_id} '
                f'({log.recipient_email}) …'
            )
            # Reset status to PENDING so the email_service will attempt send
            log.status = BookingEmailLog.STATUS_PENDING
            log.save(update_fields=['status'])

            dispatch_confirmation_email(booking_id)
            retried += 1
            logger.info(
                'retry_failed_emails command re-dispatched booking=%s', booking_id
            )

        exhausted = BookingEmailLog.objects.filter(
            status=BookingEmailLog.STATUS_FAILED,
            attempts__gte=MAX_RETRIES,
        ).count()

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(f'✔ Dispatched retry for {retried} email(s).'))
        if exhausted:
            self.stdout.write(
                self.style.ERROR(
                    f'⚠ {exhausted} email(s) have exhausted all {MAX_RETRIES} '
                    f'retries — manual intervention required.'
                )
            )
