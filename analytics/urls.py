from django.urls import path
from . import views

app_name = 'analytics'

urlpatterns = [
    # ── Dashboard HTML ─────────────────────────────────────────────
    path('', views.dashboard, name='dashboard'),

    # ── JSON API (all guarded by @admin_required) ──────────────────
    path('api/summary/',            views.api_summary,            name='api_summary'),
    path('api/revenue/',            views.api_revenue,            name='api_revenue'),
    path('api/top-movies/',         views.api_top_movies,         name='api_top_movies'),
    path('api/busiest-theaters/',   views.api_busiest_theaters,   name='api_busiest_theaters'),
    path('api/peak-hours/',         views.api_peak_hours,         name='api_peak_hours'),
    path('api/cancellations/',      views.api_cancellations,      name='api_cancellations'),
    path('api/cache/invalidate/',   views.api_cache_invalidate,   name='api_cache_invalidate'),
]
