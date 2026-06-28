"""
analytics/queries.py — All analytics aggregation queries.

Performance design principles
------------------------------
1.  NEVER load full datasets into Python memory.
    Every function uses Django ORM .values() + .annotate() which translates
    to a single SQL SELECT ... GROUP BY query evaluated entirely in the DB.

2.  DB-level aggregation only.
    We use: Count(), Sum(), Avg(), TruncDate/TruncHour from django.db.models.
    Python receives only the small aggregated result set (< 200 rows).

3.  Index usage for large datasets.
    The queries rely on indexed columns:
      - Booking.booked_at     → DateTimeField, indexed (we add index in migration)
      - Booking.movie_id      → FK index (automatic)
      - Booking.theater_id    → FK index (automatic)
      - PaymentOrder.status   → db_index=True (already set)
      - PaymentOrder.paid_at  → indexed (we add in migration)
    At 50,000+ bookings, unindexed GROUP BY on booked_at would cause full
    table scans. The index turns these into index-range scans.

4.  Date truncation at DB level.
    TruncDate/TruncHour let the DB group by day/hour without pulling
    timestamps into Python. This avoids memory-intensive Python loops.

5.  Only touch the columns needed.
    .values() selects only the GROUP BY column(s); .annotate() adds the
    aggregate. Django's query planner produces a tight index-only scan
    when the projected columns are all covered by an index.

Query catalogue
---------------
get_summary_kpis()            → 4 KPI numbers (one SELECT each, cached together)
get_revenue_by_period(period) → revenue time-series (daily / weekly / monthly)
get_top_movies(n)             → n movies ranked by booking count
get_busiest_theaters(n)       → n theaters ranked by occupancy %
get_peak_booking_hours()      → 24 rows, bookings per hour of day
get_cancellation_rate()       → cancelled vs total PaymentOrders
"""
import logging
from datetime import timedelta

from django.db.models import (
    Avg, Count, ExpressionWrapper, F, FloatField, IntegerField,
    Q, Sum, Value,
)
from django.db.models.functions import (
    ExtractHour, TruncDate, TruncMonth, TruncWeek,
)
from django.utils import timezone

from movies.models import Booking, Movie, PaymentOrder, Seat, Theater

logger = logging.getLogger('analytics')


# ---------------------------------------------------------------------------
# Helper: date windows
# ---------------------------------------------------------------------------
def _now():
    return timezone.now()

def _window(days):
    return _now() - timedelta(days=days)


# ---------------------------------------------------------------------------
# 1. KPI summary cards
# ---------------------------------------------------------------------------

def get_summary_kpis() -> dict:
    """
    Return four top-level KPI numbers in a single dict.

    Queries
    -------
    - Total confirmed revenue: SUM(amount_paise) WHERE status=PAID
    - Total bookings: COUNT(*) on Booking
    - Active movies (with at least one booking)
    - Active theaters (with at least one booking)

    Each is a single aggregation query — no Python loops.
    """
    revenue_row = PaymentOrder.objects.filter(
        status=PaymentOrder.STATUS_PAID
    ).aggregate(total=Sum('amount_paise'))
    total_revenue_paise = revenue_row['total'] or 0

    total_bookings = Booking.objects.count()

    active_movies = (
        Booking.objects.values('movie_id').distinct().count()
    )
    active_theaters = (
        Booking.objects.values('theater_id').distinct().count()
    )

    return {
        'total_revenue_inr':  total_revenue_paise / 100,
        'total_bookings':     total_bookings,
        'active_movies':      active_movies,
        'active_theaters':    active_theaters,
    }


# ---------------------------------------------------------------------------
# 2. Revenue time-series
# ---------------------------------------------------------------------------

def get_revenue_by_period(period: str = 'daily') -> list[dict]:
    """
    Revenue aggregated by day, ISO week, or month.

    period: 'daily' | 'weekly' | 'monthly'

    Returns list of {'period': date/str, 'revenue_inr': float, 'orders': int}
    sorted ascending by period.

    SQL equivalent (daily example):
        SELECT DATE(paid_at) as period,
               SUM(amount_paise)/100 as revenue_inr,
               COUNT(*) as orders
        FROM movies_paymentorder
        WHERE status='PAID' AND paid_at IS NOT NULL
          AND paid_at >= NOW() - INTERVAL '90 days'   -- daily window
        GROUP BY DATE(paid_at)
        ORDER BY period;

    Index used: pay_status_created_idx (status, created_at) covers the
    WHERE clause. paid_at index covers the date truncation.
    """
    qs = PaymentOrder.objects.filter(
        status=PaymentOrder.STATUS_PAID,
        paid_at__isnull=False,
    )

    if period == 'daily':
        qs = qs.filter(paid_at__gte=_window(90))
        trunc_fn = TruncDate('paid_at')
        label = 'day'
    elif period == 'weekly':
        qs = qs.filter(paid_at__gte=_window(365))
        trunc_fn = TruncWeek('paid_at')
        label = 'week'
    else:  # monthly
        qs = qs.filter(paid_at__gte=_window(730))
        trunc_fn = TruncMonth('paid_at')
        label = 'month'

    rows = (
        qs.annotate(period=trunc_fn)
          .values('period')
          .annotate(
              revenue_paise=Sum('amount_paise'),
              orders=Count('id'),
          )
          .order_by('period')
    )

    return [
        {
            'period':       r['period'].strftime('%Y-%m-%d') if r['period'] else '?',
            'revenue_inr':  round((r['revenue_paise'] or 0) / 100, 2),
            'orders':       r['orders'],
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# 3. Top movies by booking count
# ---------------------------------------------------------------------------

def get_top_movies(n: int = 10) -> list[dict]:
    """
    Top n movies ranked by total booking count.

    SQL:
        SELECT m.name, m.genre, COUNT(b.id) as bookings
        FROM movies_booking b
        JOIN movies_movie m ON b.movie_id = m.id
        GROUP BY m.id, m.name, m.genre
        ORDER BY bookings DESC
        LIMIT n;

    Uses FK index on booking.movie_id for the JOIN.
    """
    rows = (
        Booking.objects
        .values('movie__id', 'movie__name', 'movie__genre')
        .annotate(bookings=Count('id'))
        .order_by('-bookings')[:n]
    )
    return [
        {
            'movie_id': r['movie__id'],
            'name':     r['movie__name'],
            'genre':    r['movie__genre'],
            'bookings': r['bookings'],
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# 4. Busiest theaters by seat occupancy rate
# ---------------------------------------------------------------------------

def get_busiest_theaters(n: int = 10) -> list[dict]:
    """
    Top n theaters ranked by (booked_seats / total_seats) occupancy %.

    Two aggregation queries:
      Q1: per-theater booked seat count (COUNT on Booking grouped by theater)
      Q2: per-theater total seat count  (COUNT on Seat grouped by theater)

    Merged in Python (result sets are tiny — max ~1000 theaters).
    No full dataset scan.

    Occupancy = booked_count / total_seats * 100
    """
    booked_qs = (
        Booking.objects
        .values('theater__id', 'theater__name', 'theater__movie__name')
        .annotate(booked=Count('id'))
        .order_by('-booked')[:50]   # pre-limit to top-50 candidates
    )

    theater_ids = [r['theater__id'] for r in booked_qs]

    total_qs = (
        Seat.objects
        .filter(theater_id__in=theater_ids)
        .values('theater_id')
        .annotate(total=Count('id'))
    )
    total_map = {r['theater_id']: r['total'] for r in total_qs}

    result = []
    for r in booked_qs:
        tid   = r['theater__id']
        total = total_map.get(tid, 1)  # avoid division by zero
        occ   = round(r['booked'] / total * 100, 1)
        result.append({
            'theater_id':   tid,
            'theater_name': r['theater__name'],
            'movie_name':   r['theater__movie__name'],
            'booked':       r['booked'],
            'total_seats':  total,
            'occupancy_pct': occ,
        })

    # Re-sort by occupancy % (the pre-sort was by raw count)
    result.sort(key=lambda x: x['occupancy_pct'], reverse=True)
    return result[:n]


# ---------------------------------------------------------------------------
# 5. Peak booking hours (24-hour distribution)
# ---------------------------------------------------------------------------

def get_peak_booking_hours() -> list[dict]:
    """
    Number of bookings grouped by hour of day (0–23).

    SQL:
        SELECT EXTRACT(HOUR FROM booked_at) as hour,
               COUNT(*) as bookings
        FROM movies_booking
        GROUP BY hour
        ORDER BY hour;

    Uses booked_at index for the ExtractHour scan.
    Limited to last 180 days to keep the data fresh.
    """
    rows = (
        Booking.objects
        .filter(booked_at__gte=_window(180))
        .annotate(hour=ExtractHour('booked_at'))
        .values('hour')
        .annotate(bookings=Count('id'))
        .order_by('hour')
    )

    # Fill in missing hours with 0 so the chart has all 24 slots
    hour_map = {r['hour']: r['bookings'] for r in rows}
    return [
        {'hour': h, 'bookings': hour_map.get(h, 0)}
        for h in range(24)
    ]


# ---------------------------------------------------------------------------
# 6. Cancellation rate
# ---------------------------------------------------------------------------

def get_cancellation_rate() -> dict:
    """
    Ratio of CANCELLED + FAILED payment orders to all non-CREATED orders.

    SQL:
        SELECT
          COUNT(*) FILTER (WHERE status IN ('CANCELLED','FAILED')) as bad,
          COUNT(*) FILTER (WHERE status != 'CREATED') as total
        FROM movies_paymentorder;

    Returns {
        'cancelled':   int,
        'failed':      int,
        'paid':        int,
        'expired':     int,
        'total':       int,
        'cancel_rate': float  (%)
    }
    """
    agg = PaymentOrder.objects.aggregate(
        total=Count('id'),
        paid=Count('id', filter=Q(status=PaymentOrder.STATUS_PAID)),
        cancelled=Count('id', filter=Q(status=PaymentOrder.STATUS_CANCELLED)),
        failed=Count('id', filter=Q(status=PaymentOrder.STATUS_FAILED)),
        expired=Count('id', filter=Q(status=PaymentOrder.STATUS_EXPIRED)),
    )

    total = agg['total'] or 1
    bad   = (agg['cancelled'] or 0) + (agg['failed'] or 0)
    return {
        'paid':        agg['paid']      or 0,
        'cancelled':   agg['cancelled'] or 0,
        'failed':      agg['failed']    or 0,
        'expired':     agg['expired']   or 0,
        'total':       agg['total']     or 0,
        'cancel_rate': round(bad / total * 100, 1),
    }
