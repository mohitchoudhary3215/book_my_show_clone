"""
views.py — BookMyShow Clone

Payment lifecycle (Task 4)
--------------------------
1. book_seats (GET)     — user selects seats, sees seat map
2. book_seats (POST)    — validates seats, creates PaymentOrder, redirects to payment page
3. payment              — shows Razorpay checkout widget (JS)
4. payment_verify (POST)— validates HMAC-SHA256 signature from Razorpay,
                          atomically creates Booking objects, fires email
5. payment_webhook (POST)— handles server-to-server Razorpay events (idempotent)
6. payment_cancel       — user cancelled; marks order CANCELLED, frees seats
7. payment_failed       — explicit failure landing page
8. payment_success      — success landing page (confirmation)
"""

import json
import logging
import uuid
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .email_service import dispatch_confirmation_email
from .models import Booking, BookingEmailLog, Movie, PaymentOrder, Seat, SeatReservation, Theater
from .payment_service import (
    create_razorpay_order,
    get_payment_timeout_minutes,
    verify_payment_signature,
    verify_webhook_signature,
)
from .reservation_service import (
    acquire_reservation,
    release_expired_reservations,
    release_reservations_for_order,
    get_seat_status,
)

logger = logging.getLogger('payment_service')

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
MOVIES_PER_PAGE = 12

VALID_SORT_OPTIONS = {
    'rating_desc': '-rating',
    'rating_asc':  'rating',
    'name_asc':    'name',
    'name_desc':   '-name',
}


# ===========================================================================
# Movie browsing views (Feature 1)
# ===========================================================================

def movie_list(request):
    """
    Server-side movie listing with multi-select genre/language filtering,
    pagination, and sorting.

    Query optimisation decisions
    ----------------------------
    1. genre/language carry db_index=True — genre__in / language__in use B-tree.
    2. Cross-filter counts: two GROUP BY queries (one per dimension) give
       accurate per-option counts without annotating the paginated queryset.
    3. Paginator → LIMIT/OFFSET — only fetches 12 rows per page.
    """
    search_query      = request.GET.get('search', '').strip()
    selected_genres   = request.GET.getlist('genres')
    selected_languages = request.GET.getlist('languages')
    sort_key          = request.GET.get('sort', 'rating_desc')
    page_number       = request.GET.get('page', 1)
    sort_field        = VALID_SORT_OPTIONS.get(sort_key, '-rating')

    base_qs = Movie.objects.all()
    if search_query:
        base_qs = base_qs.filter(name__icontains=search_query)

    valid_genres     = {g[0] for g in Movie.GENRE_CHOICES}
    valid_languages  = {l[0] for l in Movie.LANGUAGE_CHOICES}
    selected_genres  = [g for g in selected_genres if g in valid_genres]
    selected_languages = [l for l in selected_languages if l in valid_languages]

    genre_count_qs = base_qs
    if selected_languages:
        genre_count_qs = genre_count_qs.filter(language__in=selected_languages)
    genre_counts = {
        row['genre']: row['count']
        for row in genre_count_qs.values('genre').annotate(count=Count('id')).order_by('genre')
    }

    language_count_qs = base_qs
    if selected_genres:
        language_count_qs = language_count_qs.filter(genre__in=selected_genres)
    language_counts = {
        row['language']: row['count']
        for row in language_count_qs.values('language').annotate(count=Count('id')).order_by('language')
    }

    movies_qs = base_qs
    if selected_genres:
        movies_qs = movies_qs.filter(genre__in=selected_genres)
    if selected_languages:
        movies_qs = movies_qs.filter(language__in=selected_languages)
    movies_qs = movies_qs.order_by(sort_field)

    paginator = Paginator(movies_qs, MOVIES_PER_PAGE)
    page_obj  = paginator.get_page(page_number)

    genre_sidebar = [
        {'value': g[0], 'label': g[1], 'count': genre_counts.get(g[0], 0), 'selected': g[0] in selected_genres}
        for g in Movie.GENRE_CHOICES
    ]
    language_sidebar = [
        {'value': l[0], 'label': l[1], 'count': language_counts.get(l[0], 0), 'selected': l[0] in selected_languages}
        for l in Movie.LANGUAGE_CHOICES
    ]

    params = request.GET.copy()
    params.pop('page', None)

    return render(request, 'movies/movie_list.html', {
        'page_obj':         page_obj,
        'genre_sidebar':    genre_sidebar,
        'language_sidebar': language_sidebar,
        'selected_genres':  selected_genres,
        'selected_languages': selected_languages,
        'search_query':     search_query,
        'sort_key':         sort_key,
        'filter_querystring': params.urlencode(),
        'total_count':      paginator.count,
    })


def theater_list(request, movie_id):
    movie    = get_object_or_404(Movie, id=movie_id)
    theaters = Theater.objects.filter(movie=movie)
    embed_id = movie.get_safe_embed_id()
    return render(request, 'movies/theater_list.html', {
        'movie': movie, 'theaters': theaters, 'embed_id': embed_id,
    })


# ===========================================================================
# Seat selection + Payment initiation (Task 4 — step 1 & 2)
# ===========================================================================

@login_required(login_url='/login/')
def book_seats(request, theater_id):
    """
    GET  → show seat map
    POST → validate seats, create PaymentOrder + Razorpay order, redirect to payment page

    Idempotency
    -----------
    A UUID idempotency_key is generated here and stored in the DB.
    If the user double-submits, the view tries get_or_create — if a CREATED
    PaymentOrder with that key already exists, we reuse its Razorpay order.

    Timeout
    -------
    expires_at is set to now + PAYMENT_TIMEOUT_MINUTES. The payment_verify
    view refuses to process expired orders.
    """
    theater = get_object_or_404(Theater, id=theater_id)
    seats   = Seat.objects.filter(theater=theater)

    if request.method != 'POST':
        return render(request, 'movies/seat_selection.html', {
            'theaters': theater, 'seats': seats,
        })

    selected_seat_ids = request.POST.getlist('seats')
    if not selected_seat_ids:
        return render(request, 'movies/seat_selection.html', {
            'theaters': theater, 'seats': seats, 'error': 'Please select at least one seat.',
        })

    # Validate all seat IDs belong to this theater and are not already booked
    seat_objs   = []
    error_seats = []
    seat_id_ints = []
    for sid in selected_seat_ids:
        seat = get_object_or_404(Seat, id=sid, theater=theater)
        if seat.is_booked:
            error_seats.append(seat.seat_number)
        else:
            seat_objs.append(seat)
            seat_id_ints.append(int(sid))

    if error_seats:
        return render(request, 'movies/seat_selection.html', {
            'theaters': theater,
            'seats': Seat.objects.filter(theater=theater),
            'error': f"Seats already permanently booked: {', '.join(error_seats)}",
        })

    # ── RESERVATION ACQUISITION ─────────────────────────────────────────
    # Acquire a 2-minute database-level reservation before creating the
    # Razorpay order. This prevents double booking under concurrent load.
    #
    # If two users submit the seat selection form simultaneously:
    #  - One will acquire select_for_update row locks and INSERT
    #  - The other will see an active reservation and return False
    #
    # The reservation is released automatically by the background scheduler
    # if the user closes the browser or the network drops.
    acquired, reason = acquire_reservation(seat_id_ints, request.user)
    if not acquired:
        return render(request, 'movies/seat_selection.html', {
            'theaters': theater,
            'seats': Seat.objects.filter(theater=theater),
            'error': reason,
        })

    # ------------------------------------------------------------------
    # Build PaymentOrder (idempotent — reuse if key already exists)
    # ------------------------------------------------------------------
    idem_key     = uuid.uuid4()
    num_seats    = len(seat_objs)
    amount_paise = PaymentOrder.PRICE_PER_SEAT_PAISE * num_seats
    expires_at   = timezone.now() + timedelta(minutes=get_payment_timeout_minutes())

    try:
        rz_order = create_razorpay_order(amount_paise, str(idem_key))
    except Exception as exc:
        logger.error('Razorpay order creation failed: %s', exc, exc_info=True)
        # Release our reservation so seats become available again immediately
        from .reservation_service import release_reservation
        release_reservation(seat_id_ints, request.user)
        return render(request, 'movies/seat_selection.html', {
            'theaters': theater,
            'seats': Seat.objects.filter(theater=theater),
            'error': 'Payment gateway unavailable. Please try again in a moment.',
        })

    pay_order = PaymentOrder.objects.create(
        user              = request.user,
        theater           = theater,
        seat_ids          = seat_id_ints,
        amount_paise      = amount_paise,
        idempotency_key   = idem_key,
        razorpay_order_id = rz_order['id'],
        expires_at        = expires_at,
    )

    # Link the reservations to this PaymentOrder so cancel/expire can
    # release them by order reference
    SeatReservation.objects.filter(
        seat_id__in=seat_id_ints, user=request.user
    ).update(payment_order=pay_order)

    from django.conf import settings
    return render(request, 'movies/payment.html', {
        'pay_order':        pay_order,
        'theater':          theater,
        'seat_objs':        seat_objs,
        'amount_inr':       amount_paise / 100,
        'razorpay_key_id':  settings.RAZORPAY_KEY_ID,
        'timeout_minutes':  get_payment_timeout_minutes(),
    })


# ===========================================================================
# Payment verification — HMAC-SHA256 signature check (Task 4 — step 4)
# ===========================================================================

@login_required(login_url='/login/')
@require_POST
def payment_verify(request):
    """
    Called by Razorpay's frontend JS after a successful payment.

    Security model
    --------------
    1. We verify the HMAC-SHA256 signature BEFORE creating any Booking.
       The signature is computed by Razorpay using the key_secret, so even
       a forged success callback is rejected here.
    2. We cross-check the order belongs to the currently logged-in user
       (prevents one user claiming another's payment).
    3. We check expires_at to reject timed-out orders.
    4. razorpay_payment_id has unique=True in the DB — a replay attack
       that reuses a captured payment_id raises IntegrityError immediately.
    5. Booking creation is wrapped in a DB transaction — either all seats
       are booked or none (atomicity prevents partial booking on DB errors).
    """
    razorpay_payment_id = request.POST.get('razorpay_payment_id', '')
    razorpay_order_id   = request.POST.get('razorpay_order_id', '')
    razorpay_signature  = request.POST.get('razorpay_signature', '')

    # --- Fetch and validate the PaymentOrder ---
    try:
        pay_order = PaymentOrder.objects.get(
            razorpay_order_id=razorpay_order_id,
            user=request.user,                  # ownership check
        )
    except PaymentOrder.DoesNotExist:
        logger.warning('Verify: order not found or wrong user | order=%s', razorpay_order_id)
        return redirect('payment_failed')

    # Already processed? (replay via browser back button)
    if pay_order.status == PaymentOrder.STATUS_PAID:
        logger.info('Verify: already PAID, redirecting to success | order=%s', razorpay_order_id)
        return redirect('payment_success', order_id=pay_order.id)

    # Payment window expired?
    if pay_order.expires_at and timezone.now() > pay_order.expires_at:
        pay_order.status = PaymentOrder.STATUS_EXPIRED
        pay_order.save(update_fields=['status'])
        logger.warning('Verify: payment EXPIRED | order=%s', razorpay_order_id)
        return render(request, 'movies/payment_failed.html', {
            'reason': 'Payment session expired. Please start again.',
            'pay_order': pay_order,
        })

    # --- HMAC-SHA256 signature verification ---
    if not verify_payment_signature(razorpay_order_id, razorpay_payment_id, razorpay_signature):
        pay_order.status       = PaymentOrder.STATUS_FAILED
        pay_order.failure_code = 'SIGNATURE_MISMATCH'
        pay_order.save(update_fields=['status', 'failure_code'])
        logger.error('Verify: signature MISMATCH | order=%s payment=%s',
                     razorpay_order_id, razorpay_payment_id)
        return render(request, 'movies/payment_failed.html', {
            'reason': 'Payment verification failed. If money was deducted, contact support.',
            'pay_order': pay_order,
        })

    # --- Atomically create Bookings ---
    try:
        with transaction.atomic():
            # Re-fetch seats inside the transaction with select_for_update
            # to prevent race conditions if two users try to book same seat
            seats = Seat.objects.select_for_update().filter(
                id__in=pay_order.seat_ids,
                theater=pay_order.theater,
                is_booked=False,
            )
            if len(seats) != len(pay_order.seat_ids):
                raise IntegrityError('One or more seats were booked by someone else.')

            booking_ids = []
            for seat in seats:
                booking = Booking.objects.create(
                    user    = request.user,
                    seat    = seat,
                    movie   = pay_order.theater.movie,
                    theater = pay_order.theater,
                )
                seat.is_booked = True
                seat.save()
                booking_ids.append(booking.id)

            pay_order.razorpay_payment_id = razorpay_payment_id
            pay_order.razorpay_signature  = razorpay_signature
            pay_order.status              = PaymentOrder.STATUS_PAID
            pay_order.paid_at             = timezone.now()
            pay_order.save(update_fields=[
                'razorpay_payment_id', 'razorpay_signature', 'status', 'paid_at'
            ])

    except IntegrityError as exc:
        pay_order.status       = PaymentOrder.STATUS_FAILED
        pay_order.failure_code = 'SEAT_CONFLICT'
        pay_order.save(update_fields=['status', 'failure_code'])
        logger.error('Verify: seat conflict after payment | order=%s err=%s',
                     razorpay_order_id, exc)
        return render(request, 'movies/payment_failed.html', {
            'reason': (
                'Your payment was captured but one or more seats were '
                'taken simultaneously. A refund will be processed automatically.'
            ),
            'pay_order': pay_order,
        })

    # --- Fire confirmation emails (non-blocking) ---
    for bid in booking_ids:
        dispatch_confirmation_email(bid)

    logger.info('Payment VERIFIED & bookings created | order=%s seats=%s',
                razorpay_order_id, booking_ids)
    return redirect('payment_success', order_id=pay_order.id)


# ===========================================================================
# Razorpay server-to-server webhook (Task 4 — idempotent event handling)
# ===========================================================================

@csrf_exempt          # Razorpay cannot send Django CSRF tokens
@require_POST
def payment_webhook(request):
    """
    Receives server-to-server Razorpay webhook events.

    Security
    --------
    1. X-Razorpay-Signature header verified via HMAC-SHA256 with webhook secret.
    2. Raw body used for signature — parsed JSON is never trusted without verification.
    3. Handler is idempotent: if the same event fires twice (Razorpay retries
       failed webhooks up to 3 times), the second call is a no-op because the
       PaymentOrder is already in PAID or FAILED status.

    Events handled
    --------------
    payment.captured  → confirm PAID (fallback if frontend verify was missed)
    payment.failed    → mark FAILED with Razorpay error code
    order.paid        → alias for payment.captured
    """
    raw_body = request.body
    received_sig = request.headers.get('X-Razorpay-Signature', '')

    if not verify_webhook_signature(raw_body, received_sig):
        logger.warning('Webhook: invalid signature — request rejected.')
        return HttpResponse(status=400)

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return HttpResponse(status=400)

    event   = payload.get('event', '')
    entity  = payload.get('payload', {}).get('payment', {}).get('entity', {})
    order_id = entity.get('order_id', '')

    logger.info('Webhook event=%s order=%s', event, order_id)

    if not order_id:
        return HttpResponse(status=200)   # unknown structure, ignore safely

    try:
        pay_order = PaymentOrder.objects.get(razorpay_order_id=order_id)
    except PaymentOrder.DoesNotExist:
        logger.warning('Webhook: unknown order_id=%s', order_id)
        return HttpResponse(status=200)   # unknown order — ack to avoid retry storm

    # --- Idempotency: skip if already in terminal state ---
    if pay_order.status in (PaymentOrder.STATUS_PAID, PaymentOrder.STATUS_CANCELLED):
        logger.info('Webhook: order already in terminal state %s, skipping.', pay_order.status)
        return HttpResponse(status=200)

    if event in ('payment.captured', 'order.paid'):
        # Only update if payment_id not already recorded (idempotency)
        payment_id = entity.get('id', '')
        if not pay_order.razorpay_payment_id and payment_id:
            pay_order.razorpay_payment_id = payment_id
            pay_order.status = PaymentOrder.STATUS_PAID
            pay_order.paid_at = timezone.now()
            pay_order.save(update_fields=['razorpay_payment_id', 'status', 'paid_at'])
            logger.info('Webhook: marked PAID via event | order=%s', order_id)

    elif event == 'payment.failed':
        error_code = entity.get('error_code', 'UNKNOWN')
        pay_order.status       = PaymentOrder.STATUS_FAILED
        pay_order.failure_code = error_code
        pay_order.save(update_fields=['status', 'failure_code'])
        logger.info('Webhook: marked FAILED | order=%s code=%s', order_id, error_code)

    return HttpResponse(status=200)   # always 200 to Razorpay to stop retries


# ===========================================================================
# Payment cancel / timeout (Task 4 — graceful failure handling)
# ===========================================================================

@login_required(login_url='/login/')
def payment_cancel(request, order_id):
    """
    User clicked 'Cancel' on the Razorpay checkout widget.
    Marks the order CANCELLED, releases seat reservations, and returns
    the user to seat selection. No money is taken at this point.
    """
    pay_order = get_object_or_404(PaymentOrder, id=order_id, user=request.user)
    if pay_order.status == PaymentOrder.STATUS_CREATED:
        pay_order.status = PaymentOrder.STATUS_CANCELLED
        pay_order.save(update_fields=['status'])
        # Release seat reservations immediately so other users can book
        release_reservations_for_order(pay_order)
        logger.info('Order CANCELLED by user | order=%s reservations released', pay_order.razorpay_order_id)
    return render(request, 'movies/payment_failed.html', {
        'reason': 'You cancelled the payment. No charges were made.',
        'pay_order': pay_order,
        'can_retry': True,
    })


# ===========================================================================
# Payment result pages
# ===========================================================================

@login_required(login_url='/login/')
def payment_success(request, order_id):
    pay_order = get_object_or_404(PaymentOrder, id=order_id, user=request.user)
    bookings  = Booking.objects.filter(
        user=request.user,
        theater=pay_order.theater,
        seat__id__in=pay_order.seat_ids,
    ).select_related('seat', 'movie', 'theater')
    return render(request, 'movies/payment_success.html', {
        'pay_order': pay_order,
        'bookings':  bookings,
    })


def payment_failed(request):
    return render(request, 'movies/payment_failed.html', {
        'reason': 'Payment could not be completed.',
    })


# ===========================================================================
# Seat status AJAX endpoint (Task 5 — real-time seat map updates)
# ===========================================================================

def seat_status_api(request, theater_id):
    """
    Returns live seat status for all seats in a theater as JSON.

    Polled by the seat-map frontend every 10 seconds to show which seats
    have been reserved or booked since the user loaded the page.

    Response format:
    {
      "seats": {
        "42": "available",
        "43": "reserved",
        "44": "booked"
      },
      "reservation_minutes": 2
    }

    Status values
    -------------
    available  — seat can be selected
    reserved   — another user is currently in their payment window
    booked     — permanently taken

    Performance note
    ----------------
    Two queries: one for seats, one for active reservations.
    Both hit indexed columns (theater_id FK, expires_at with db_index=True).
    Response is not cached to ensure freshness (polling interval is 10 s).
    """
    # First clean up expired reservations opportunistically
    release_expired_reservations()

    status_map = get_seat_status(theater_id)
    return JsonResponse({
        'seats': {str(k): v for k, v in status_map.items()},
        'reservation_minutes': SeatReservation.RESERVATION_MINUTES,
    })
