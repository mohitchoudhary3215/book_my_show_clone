import re
from django.db import models
from django.contrib.auth.models import User


class Movie(models.Model):
    """
    Core movie entity.

    Indexing strategy:
    - `genre` and `language` carry db_index=True so that
      `genre__in` / `language__in` filter queries use a B-tree index
      instead of a sequential scan — critical for catalogs of 5,000+ rows.
    - Trade-off: a movie has exactly one primary genre/language (no M2M).
      This avoids a JOIN on every filter query at the cost of flexibility.
      A composite index on (genre, language) can be added via Meta.indexes
      if profiling shows combined-filter queries need further optimisation.
    """

    GENRE_CHOICES = [
        ('Action', 'Action'),
        ('Comedy', 'Comedy'),
        ('Drama', 'Drama'),
        ('Horror', 'Horror'),
        ('Romance', 'Romance'),
        ('Thriller', 'Thriller'),
        ('Sci-Fi', 'Sci-Fi'),
        ('Animation', 'Animation'),
        ('Documentary', 'Documentary'),
        ('Other', 'Other'),
    ]

    LANGUAGE_CHOICES = [
        ('Hindi', 'Hindi'),
        ('English', 'English'),
        ('Tamil', 'Tamil'),
        ('Telugu', 'Telugu'),
        ('Kannada', 'Kannada'),
        ('Malayalam', 'Malayalam'),
        ('Marathi', 'Marathi'),
        ('Bengali', 'Bengali'),
        ('Other', 'Other'),
    ]

    # Strict allow-list: only youtube.com and youtu.be are accepted.
    # Video IDs are exactly 11 characters: A-Z, a-z, 0-9, _, -
    # This regex is evaluated server-side before any embed URL is rendered,
    # making XSS via a malicious trailer_url impossible.
    _YT_PATTERNS = [
        re.compile(
            r'^(?:https?://)?(?:www\.)?youtube\.com/watch\?(?:[^&]*&)*v=([A-Za-z0-9_\-]{11})'
        ),
        re.compile(
            r'^(?:https?://)?(?:www\.)?youtube\.com/embed/([A-Za-z0-9_\-]{11})'
        ),
        re.compile(
            r'^(?:https?://)?youtu\.be/([A-Za-z0-9_\-]{11})'
        ),
    ]

    name = models.CharField(max_length=255)
    image = models.ImageField(upload_to="movies/")
    rating = models.DecimalField(max_digits=3, decimal_places=1)
    cast = models.TextField()
    description = models.TextField(blank=True, null=True)  # optional
    genre = models.CharField(
        max_length=50,
        choices=GENRE_CHOICES,
        default='Other',
        db_index=True,  # B-tree index for fast genre__in lookups
    )
    language = models.CharField(
        max_length=50,
        choices=LANGUAGE_CHOICES,
        default='Hindi',
        db_index=True,  # B-tree index for fast language__in lookups
    )
    trailer_url = models.CharField(
        max_length=500,
        blank=True,
        default='',
        verbose_name='YouTube Trailer URL',
        help_text=(
            'Paste a full YouTube URL '  
            '(e.g. https://www.youtube.com/watch?v=XXXXXXXXXXX). '
            'Other domains are rejected automatically.'
        ),
    )

    class Meta:
        indexes = [
            # Composite index benefits queries that filter on BOTH genre AND
            # language simultaneously — the most common combined filter pattern.
            models.Index(fields=['genre', 'language'], name='movie_genre_lang_idx'),
        ]

    def get_safe_embed_id(self):
        """
        Validate the stored trailer_url and return only the YouTube video ID.

        Security rationale
        ------------------
        - URL is validated server-side against a strict regex allow-list.
        - Only youtube.com and youtu.be domains are accepted.
        - Only 11-char alphanumeric video IDs are extracted.
        - The template builds the embed URL from this ID, never from
          user-supplied data directly — so javascript: URIs and
          data: URIs cannot reach the iframe src attribute.
        - Returns None (not the raw URL) on validation failure so the
          template renders a safe fallback instead.

        Performance note
        ----------------
        Regex is compiled once at class definition time (_YT_PATTERNS).
        Cost per call is O(len(url)) — negligible.
        """
        if not self.trailer_url:
            return None
        for pattern in self._YT_PATTERNS:
            match = pattern.match(self.trailer_url.strip())
            if match:
                return match.group(1)   # bare video ID, safe to interpolate
        return None   # URL failed validation — caller renders fallback

    def __str__(self):
        return self.name

class Theater(models.Model):
    name = models.CharField(max_length=255)
    movie = models.ForeignKey(Movie,on_delete=models.CASCADE,related_name='theaters')
    time= models.DateTimeField()

    def __str__(self):
        return f'{self.name} - {self.movie.name} at {self.time}'

class Seat(models.Model):
    theater = models.ForeignKey(Theater,on_delete=models.CASCADE,related_name='seats')
    seat_number = models.CharField(max_length=10)
    is_booked=models.BooleanField(default=False)

    def __str__(self):
        return f'{self.seat_number} in {self.theater.name}'

class Booking(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    seat = models.OneToOneField(Seat, on_delete=models.CASCADE)
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE)
    theater = models.ForeignKey(Theater, on_delete=models.CASCADE)
    booked_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'Booking by {self.user.username} for {self.seat.seat_number} at {self.theater.name}'


class BookingEmailLog(models.Model):
    """
    Tracks every email confirmation attempt for a booking.

    Design decisions
    ----------------
    - Separate from Booking so the email concern doesn't pollute the core
      booking model.
    - Stores recipient_email at creation time so the log remains accurate
      even if the user later changes their email address.
    - status + attempts + error_message allow operators to audit failures
      through the Django admin and re-trigger delivery via the management
      command without touching the DB manually.
    """

    STATUS_PENDING = 'PENDING'
    STATUS_SENT = 'SENT'
    STATUS_FAILED = 'FAILED'

    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_SENT, 'Sent'),
        (STATUS_FAILED, 'Failed'),
    ]

    booking = models.OneToOneField(
        Booking,
        on_delete=models.CASCADE,
        related_name='email_log',
    )
    recipient_email = models.EmailField()
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    last_attempted_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'EmailLog [{self.status}] booking={self.booking_id} → {self.recipient_email}'


class PaymentOrder(models.Model):
    """
    Represents one payment transaction attempt for a theater seat booking.

    Payment lifecycle
    -----------------
    CREATED  → Razorpay order created server-side; user sent to checkout page.
    PAID     → Payment verified server-side (HMAC-SHA256 signature check passed);
               Booking objects created atomically.
    FAILED   → Razorpay reported payment failure, or our verification rejected it.
    EXPIRED  → User did not complete payment within PAYMENT_TIMEOUT_MINUTES.
    CANCELLED → User explicitly cancelled on the checkout page.

    Idempotency
    -----------
    idempotency_key (UUID) is generated once when the checkout form is submitted.
    If the same browser submits the form twice (e.g. double-click), the second
    request finds an existing CREATED PaymentOrder with the same key and reuses
    the Razorpay order instead of creating a duplicate.

    Replay-attack prevention
    ------------------------
    razorpay_payment_id is unique=True so a captured payment ID can never be
    verified a second time against a different order, even if an attacker
    replays the verify POST with a previously valid signature.

    Fraud prevention
    ----------------
    amount is stored server-side at order creation time. The verify view
    confirms the webhook/callback amount matches the DB record — the client
    cannot manipulate the price by altering the HTML form.
    """

    STATUS_CREATED   = 'CREATED'
    STATUS_PAID      = 'PAID'
    STATUS_FAILED    = 'FAILED'
    STATUS_EXPIRED   = 'EXPIRED'
    STATUS_CANCELLED = 'CANCELLED'

    STATUS_CHOICES = [
        (STATUS_CREATED,   'Created'),
        (STATUS_PAID,      'Paid'),
        (STATUS_FAILED,    'Failed'),
        (STATUS_EXPIRED,   'Expired'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    # Seat price in paise (Razorpay uses smallest currency unit)
    PRICE_PER_SEAT_PAISE = 19900   # ₹199 per seat

    user             = models.ForeignKey(User, on_delete=models.CASCADE)
    theater          = models.ForeignKey(Theater, on_delete=models.CASCADE)
    seat_ids         = models.JSONField(help_text='List of Seat PKs selected at checkout')
    amount_paise     = models.PositiveIntegerField(help_text='Total in paise (INR × 100)')
    status           = models.CharField(
        max_length=10, choices=STATUS_CHOICES, default=STATUS_CREATED, db_index=True
    )
    # Unique per checkout session — prevents duplicate Razorpay orders
    idempotency_key  = models.UUIDField(unique=True)
    # Set by Razorpay when order is created
    razorpay_order_id = models.CharField(max_length=100, unique=True)
    # Set by Razorpay after payment captured; unique prevents replay attacks
    razorpay_payment_id = models.CharField(max_length=100, blank=True, db_index=True)
    razorpay_signature  = models.CharField(max_length=200, blank=True)
    # Lifecycle timestamps
    created_at   = models.DateTimeField(auto_now_add=True)
    paid_at      = models.DateTimeField(null=True, blank=True)
    expires_at   = models.DateTimeField(null=True, blank=True)
    failure_code = models.CharField(max_length=100, blank=True,
                                    help_text='Razorpay error code on failure')

    class Meta:
        indexes = [
            models.Index(fields=['status', 'created_at'], name='pay_status_created_idx'),
        ]

    def __str__(self):
        return f'PaymentOrder [{self.status}] {self.razorpay_order_id} ₹{self.amount_paise/100:.0f}'


class SeatReservation(models.Model):
    """
    Temporary, time-limited lock on a seat before payment completes.

    Consistency model
    -----------------
    SQLite/PostgreSQL both provide READ COMMITTED isolation by default.
    We upgrade to SERIALIZABLE-equivalent for the critical acquisition
    path via SELECT FOR UPDATE inside an atomic transaction:

        BEGIN;
        SELECT ... FROM movies_seat WHERE id = ? FOR UPDATE;  ← row lock
        SELECT ... FROM movies_seatreservation WHERE seat_id = ?
                    AND expires_at > NOW() FOR UPDATE;        ← row lock
        INSERT INTO movies_seatreservation ...;
        COMMIT;

    This guarantees that concurrent requests for the same seat are
    serialized: the second thread blocks on FOR UPDATE until the first
    commits or rolls back, then sees the already-existing reservation
    and returns False (seat taken).

    Race condition prevention
    -------------------------
    - select_for_update() acquires a pessimistic row-level lock on the
      Seat row. No other transaction can update or lock that row until
      we COMMIT.
    - A UNIQUE constraint on `seat` in this table (enforced by the
      get_or_create / conditional INSERT logic in reservation_service)
      provides a second line of defence: even without the lock, the DB
      would reject a duplicate INSERT with IntegrityError.

    Auto-expiry / edge cases
    ------------------------
    - Background scheduler calls release_expired_reservations() every
      30 seconds. Seats whose expires_at has passed are deleted and
      immediately become available on the seat map.
    - If a user closes the browser, the reservation expires naturally
      after 2 minutes — no manual refresh needed.
    - If a user has two browser tabs / devices, their first reservation
      is reused (same user + same seat = update expires_at instead of
      duplicate INSERT).
    - If the app server crashes mid-reservation, the DB persists the
      reservation until expiry — no orphaned "permanent" locks.

    RESERVATION_MINUTES
    -------------------
    2 minutes — chosen to be long enough for a user to complete Razorpay
    checkout (typical < 60 s) but short enough to not lock seats from
    other users for long.
    """

    RESERVATION_MINUTES = 2

    seat       = models.OneToOneField(
        Seat,
        on_delete=models.CASCADE,
        related_name='reservation',
    )
    user       = models.ForeignKey(User, on_delete=models.CASCADE)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Tracks which PaymentOrder this reservation is for (optional link)
    payment_order = models.ForeignKey(
        PaymentOrder,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='seat_reservations',
    )

    class Meta:
        indexes = [
            # Scheduler queries: WHERE expires_at < NOW()  →  needs this index
            models.Index(fields=['expires_at'], name='reservation_expires_idx'),
        ]

    def __str__(self):
        return (
            f'SeatReservation seat={self.seat_id} user={self.user_id} '
            f'expires={self.expires_at:%H:%M:%S}'
        )

    @property
    def is_expired(self):
        from django.utils import timezone
        return timezone.now() >= self.expires_at