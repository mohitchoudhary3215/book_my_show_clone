"""
analytics/views.py — Analytics dashboard views.

Access control
--------------
Every view uses @admin_required which checks request.user.is_superuser
on every request. Session data cannot be manipulated to grant superuser
status — it is always re-read from the DB.

Caching
-------
Each analytics JSON endpoint is cached independently with its own TTL
so partial refreshes are possible. The dashboard HTML page itself is
not cached (it's a thin shell that loads data via AJAX).

API design
----------
All data is served as JSON from dedicated endpoints. The HTML page
only contains the chart scaffolding. This pattern means:
- The page renders in < 50ms even when the DB queries take longer.
- Each chart panel can be refreshed independently.
- AJAX callers get 403 if their session expires (admin_required handles it).
"""
import json
import logging
import time

from django.http import JsonResponse
from django.shortcuts import render

from . import cache_service as cache
from . import queries
from .decorators import admin_required

logger = logging.getLogger('analytics')


# ---------------------------------------------------------------------------
# Dashboard HTML shell
# ---------------------------------------------------------------------------

@admin_required
def dashboard(request):
    """
    Render the analytics dashboard HTML.
    Data is loaded asynchronously by the frontend via the JSON API endpoints.
    """
    return render(request, 'analytics/dashboard.html', {
        'admin_user': request.user.username,
    })


# ---------------------------------------------------------------------------
# JSON API endpoints — each cached independently
# ---------------------------------------------------------------------------

@admin_required
def api_summary(request):
    """KPI summary cards — cached 5 min."""
    data = cache.get('summary')
    if data is None:
        t0   = time.monotonic()
        data = queries.get_summary_kpis()
        ms   = round((time.monotonic() - t0) * 1000)
        data['_query_ms'] = ms
        cache.set('summary', data, cache.TTL_SHORT)
        logger.info('api_summary computed in %dms', ms)
    return JsonResponse(data)


@admin_required
def api_revenue(request):
    """
    Revenue time-series.
    Query param: ?period=daily|weekly|monthly  (default: daily)
    Cached per-period independently.
    """
    period = request.GET.get('period', 'daily')
    if period not in ('daily', 'weekly', 'monthly'):
        period = 'daily'

    cache_key = f'revenue_{period}'
    data = cache.get(cache_key)
    if data is None:
        t0   = time.monotonic()
        rows = queries.get_revenue_by_period(period)
        ms   = round((time.monotonic() - t0) * 1000)
        data = {'period': period, 'rows': rows, '_query_ms': ms}
        cache.set(cache_key, data, cache.TTL_SHORT)
        logger.info('api_revenue [%s] computed in %dms, %d rows', period, ms, len(rows))
    return JsonResponse(data)


@admin_required
def api_top_movies(request):
    """Top 10 movies by bookings — cached 10 min."""
    data = cache.get('top_movies')
    if data is None:
        t0   = time.monotonic()
        rows = queries.get_top_movies(10)
        ms   = round((time.monotonic() - t0) * 1000)
        data = {'movies': rows, '_query_ms': ms}
        cache.set('top_movies', data, cache.TTL_MEDIUM)
        logger.info('api_top_movies computed in %dms, %d rows', ms, len(rows))
    return JsonResponse(data)


@admin_required
def api_busiest_theaters(request):
    """Top 10 theaters by occupancy — cached 5 min."""
    data = cache.get('busiest_theaters')
    if data is None:
        t0   = time.monotonic()
        rows = queries.get_busiest_theaters(10)
        ms   = round((time.monotonic() - t0) * 1000)
        data = {'theaters': rows, '_query_ms': ms}
        cache.set('busiest_theaters', data, cache.TTL_SHORT)
        logger.info('api_busiest_theaters computed in %dms, %d rows', ms, len(rows))
    return JsonResponse(data)


@admin_required
def api_peak_hours(request):
    """24-hour booking distribution — cached 10 min."""
    data = cache.get('peak_hours')
    if data is None:
        t0   = time.monotonic()
        rows = queries.get_peak_booking_hours()
        ms   = round((time.monotonic() - t0) * 1000)
        data = {'hours': rows, '_query_ms': ms}
        cache.set('peak_hours', data, cache.TTL_MEDIUM)
        logger.info('api_peak_hours computed in %dms, %d rows', ms, len(rows))
    return JsonResponse(data)


@admin_required
def api_cancellations(request):
    """Cancellation / failure rate — cached 5 min."""
    data = cache.get('cancellation_rate')
    if data is None:
        t0   = time.monotonic()
        data = queries.get_cancellation_rate()
        ms   = round((time.monotonic() - t0) * 1000)
        data['_query_ms'] = ms
        cache.set('cancellation_rate', data, cache.TTL_SHORT)
        logger.info('api_cancellations computed in %dms', ms)
    return JsonResponse(data)


@admin_required
def api_cache_invalidate(request):
    """
    POST-only endpoint to clear all analytics caches.
    Called after bulk data imports or manual refresh.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required.'}, status=405)
    cache.invalidate_all()
    logger.info('Analytics cache manually invalidated by %s', request.user.username)
    return JsonResponse({'ok': True, 'message': 'Cache cleared.'})
