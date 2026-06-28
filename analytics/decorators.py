"""
analytics/decorators.py — Role-based access control for the analytics dashboard.

Security model
--------------
Django's built-in permission system has two relevant flags:

  is_staff    → can log into /admin/; broadly granted to many staff
  is_superuser → has ALL permissions implicitly; granted only to admins

We require is_superuser (not just is_staff) for the analytics dashboard
because it contains aggregated financial and operational data.  A staff
member (e.g. a theater manager) must not be able to see total revenue or
other users' booking data.

Privilege escalation prevention
---------------------------------
1. admin_required decorator re-checks the DB flag on every request —
   there is no session token that encodes the role. Even if a user's
   session is stolen, the attacker needs the account to still be
   superuser in the DB.

2. The decorator redirects non-superusers to the public login page
   with a ?next= parameter, never to /admin/ (which could hint at the
   admin URL structure).

3. API endpoints (JSON responses) also go through admin_required, so
   AJAX calls from an ordinary browser session get a 403, not data.

4. Django's session middleware rotates the session ID on login, and
   SESSION_COOKIE_HTTPONLY=True prevents JS access to the cookie —
   both are Django defaults.
"""
import functools
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect

logger = logging.getLogger('analytics')


def admin_required(view_func):
    """
    Decorator that restricts a view to superusers only.

    Non-authenticated users  → redirect to /login/?next=<url>
    Authenticated non-superusers → redirect to /login/?next=<url>
                                   (same destination — reveals nothing)
    Superusers → view executes normally

    For AJAX / API requests (X-Requested-With: XMLHttpRequest), returns
    HTTP 403 JSON instead of a redirect so JS callers get a clear signal.
    """
    @functools.wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'error': 'Authentication required.'}, status=401)
            return redirect(f'/login/?next={request.path}')

        if not request.user.is_superuser:
            logger.warning(
                'Unauthorized analytics access attempt | user=%s ip=%s path=%s',
                request.user.username,
                request.META.get('REMOTE_ADDR', '?'),
                request.path,
            )
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'error': 'Superuser access required.'}, status=403)
            # Redirect without hinting that a special admin path exists
            return redirect(f'/login/?next={request.path}')

        return view_func(request, *args, **kwargs)

    return wrapper
