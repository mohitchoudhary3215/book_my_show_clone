from django.contrib import admin
from django.utils import timezone
from .models import Movie, Theater, Seat, Booking, BookingEmailLog, PaymentOrder, SeatReservation

@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):
    list_display = ['name', 'genre', 'language', 'rating', 'cast', 'description', 'trailer_url']
    list_filter = ['genre', 'language']
    search_fields = ['name', 'cast']
    list_per_page = 50

@admin.register(Theater)
class TheaterAdmin(admin.ModelAdmin):
    list_display = ['name', 'movie', 'time']

@admin.register(Seat)
class SeatAdmin(admin.ModelAdmin):
    list_display = ['theater', 'seat_number', 'is_booked']

@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ['user', 'seat', 'movie', 'theater', 'booked_at']


@admin.register(BookingEmailLog)
class BookingEmailLogAdmin(admin.ModelAdmin):
    """
    Operator dashboard for email delivery monitoring.
    Allows filtering by status, searching by recipient, and viewing
    the full error message for any failed delivery without DB access.
    """
    list_display = [
        'booking', 'recipient_email', 'status',
        'attempts', 'last_attempted_at', 'sent_at',
    ]
    list_filter = ['status']
    search_fields = ['recipient_email', 'booking__id']
    readonly_fields = [
        'booking', 'recipient_email', 'status', 'attempts',
        'last_attempted_at', 'sent_at', 'error_message', 'created_at',
    ]
    ordering = ['-created_at']
    list_per_page = 50


@admin.register(PaymentOrder)
class PaymentOrderAdmin(admin.ModelAdmin):
    """
    Full payment audit dashboard.
    All fields are read-only to prevent accidental mutation of financial records.
    """
    list_display = [
        'id', 'user', 'theater', 'status', 'amount_paise',
        'razorpay_order_id', 'razorpay_payment_id', 'created_at', 'paid_at',
    ]
    list_filter  = ['status']
    search_fields = ['razorpay_order_id', 'razorpay_payment_id', 'user__username']
    readonly_fields = [
        'user', 'theater', 'seat_ids', 'amount_paise', 'status',
        'idempotency_key', 'razorpay_order_id', 'razorpay_payment_id',
        'razorpay_signature', 'created_at', 'paid_at', 'expires_at', 'failure_code',
    ]
    ordering     = ['-created_at']
    list_per_page = 50


@admin.register(SeatReservation)
class SeatReservationAdmin(admin.ModelAdmin):
    """
    Live view of all active seat reservations.

    Operators can see which seats are currently locked, by whom, and
    when the lock expires. All fields are read-only — reservations are
    managed automatically by the system.

    Use the 'release_reservations' management command for manual intervention.
    """
    list_display = [
        'id', 'seat', 'user', 'expires_at', 'is_expired_display', 'payment_order', 'created_at',
    ]
    list_filter  = []
    search_fields = ['seat__seat_number', 'user__username']
    readonly_fields = ['seat', 'user', 'expires_at', 'created_at', 'payment_order']
    ordering     = ['expires_at']
    list_per_page = 100

    @admin.display(description='Expired?', boolean=True)
    def is_expired_display(self, obj):
        return timezone.now() >= obj.expires_at
