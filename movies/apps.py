from django.apps import AppConfig


class MoviesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'movies'

    def ready(self):
        """
        Start the background seat-reservation cleanup scheduler.

        ready() is called once after all models are loaded. We guard against
        double-starts in reservation_service.start_scheduler() using a
        threading.Lock, so manage.py commands (which also call ready()) don't
        start duplicate threads.

        The scheduler is a daemon thread — it exits automatically when the
        Django process exits (runserver restart, gunicorn worker reload, etc.)
        Expired reservations are cleaned up within CLEANUP_INTERVAL_SEC (30 s)
        of the next server start even if the process restarted mid-cycle.
        """
        import os
        # Only start in the main process (not in manage.py migrate, shell, etc.)
        # RUN_MAIN is set by Django's auto-reloader in the child process.
        # On production (gunicorn), RUN_MAIN is not set — we start unconditionally.
        run_main = os.environ.get('RUN_MAIN')
        if run_main == 'true' or run_main is None:
            from .reservation_service import start_scheduler
            start_scheduler()
