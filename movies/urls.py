from django.urls import path
from . import views

urlpatterns = [
    # ── Movie browsing ────────────────────────────────────────────────
    path('',                                views.movie_list,      name='movie_list'),
    path('<int:movie_id>/theaters',         views.theater_list,    name='theater_list'),

    # ── Seat selection ────────────────────────────────────────────────
    path('theater/<int:theater_id>/seats/book/', views.book_seats, name='book_seats'),

    # ── Real-time seat status (AJAX polling) ──────────────────────────
    path('theater/<int:theater_id>/seats/status/', views.seat_status_api, name='seat_status_api'),

    # ── Payment lifecycle ─────────────────────────────────────────────
    path('payment/verify/',                       views.payment_verify,  name='payment_verify'),
    path('payment/webhook/',                      views.payment_webhook, name='payment_webhook'),
    path('payment/<int:order_id>/cancel/',        views.payment_cancel,  name='payment_cancel'),
    path('payment/<int:order_id>/success/',       views.payment_success, name='payment_success'),
    path('payment/failed/',                       views.payment_failed,  name='payment_failed'),
]