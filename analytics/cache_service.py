"""
analytics/cache_service.py — TTL-based in-memory cache for analytics data.

Cache strategy
--------------
We use Django's built-in LocMemCache (configured in settings as the
'analytics' cache alias). This is a per-process, thread-safe dictionary
with TTL expiry.

Why not Redis?
--------------
Redis adds broker infrastructure (install, port, auth, restart policy)
that is unnecessary for a student project running on a single server.
LocMemCache provides the same TTL-based invalidation semantics with zero
dependencies. Switching to Redis later requires changing only the CACHES
setting — the call sites here use the cache alias and are unaffected.

TTL design
----------
- Dashboard summary (KPI cards):    5 minutes  — acceptable staleness
- Revenue time-series:              5 minutes
- Top movies:                       10 minutes — changes slowly
- Peak hours:                       10 minutes — historical, rarely changes
- Busiest theaters:                 5 minutes
- Cancellation rate:                5 minutes

Cache key namespace
-------------------
All keys are prefixed with 'analytics:' to avoid collisions with other
cache users in the same Django process.

Invalidation
------------
write_invalidate_analytics() clears the entire 'analytics:' namespace.
Called after bulk data import (seed command) to prevent stale cache
serving old data. In production, hook this to post_save signals on
Booking and PaymentOrder models.
"""
import logging
from django.core.cache import caches

logger = logging.getLogger('analytics')

# TTL constants (seconds)
TTL_SHORT  = 5 * 60     #  5 minutes
TTL_MEDIUM = 10 * 60    # 10 minutes

NAMESPACE  = 'analytics:'

# All registered cache keys — used for bulk invalidation
_ALL_KEYS = [
    'summary',
    'revenue_daily',
    'revenue_weekly',
    'revenue_monthly',
    'top_movies',
    'busiest_theaters',
    'peak_hours',
    'cancellation_rate',
]


def _cache():
    """Return the 'analytics' cache backend."""
    return caches['analytics']


def get(key: str):
    """Fetch a value from the analytics cache. Returns None on miss."""
    value = _cache().get(NAMESPACE + key)
    if value is not None:
        logger.debug('Cache HIT  | key=%s', key)
    else:
        logger.debug('Cache MISS | key=%s', key)
    return value


def set(key: str, value, ttl: int = TTL_SHORT):
    """Store a value in the analytics cache with a TTL."""
    _cache().set(NAMESPACE + key, value, ttl)
    logger.debug('Cache SET  | key=%s ttl=%ds', key, ttl)


def invalidate_all():
    """Clear all analytics cache keys (call after bulk data changes)."""
    c = _cache()
    for key in _ALL_KEYS:
        c.delete(NAMESPACE + key)
    logger.info('Analytics cache INVALIDATED (all keys cleared).')


def cached(key: str, ttl: int = TTL_SHORT):
    """
    Decorator factory: cache the return value of a zero-arg callable.

    Usage:
        data = cached('top_movies', TTL_MEDIUM)(compute_top_movies)
    """
    def decorator(fn):
        import functools
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            hit = get(key)
            if hit is not None:
                return hit
            result = fn(*args, **kwargs)
            set(key, result, ttl)
            return result
        return wrapper
    return decorator
