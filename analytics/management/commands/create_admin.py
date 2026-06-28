"""
Management command: create_admin

Creates a superuser with a securely hashed password.
This is the recommended way to create the analytics dashboard admin.

Security
--------
- Password is hashed using Django's PBKDF2-SHA256 (default hasher).
  The hash is stored in auth_user.password — never the plaintext.
- The password can be passed via the ADMIN_PASSWORD environment variable
  to avoid it appearing in shell history.
- Sets is_superuser=True AND is_staff=True so the account can access
  both /admin/ and /analytics/.

Usage
-----
    python manage.py create_admin
    (prompts for username, email, password)

    # Or non-interactively via env var (CI / deployment):
    set ADMIN_PASSWORD=YourSecurePass123
    python manage.py create_admin --username admin --email admin@example.com --use-env
"""
import os

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
import getpass


class Command(BaseCommand):
    help = 'Create a superuser for the analytics dashboard.'

    def add_arguments(self, parser):
        parser.add_argument('--username', default=None, help='Admin username')
        parser.add_argument('--email',    default=None, help='Admin email')
        parser.add_argument(
            '--use-env', action='store_true', default=False,
            help='Read password from ADMIN_PASSWORD environment variable.',
        )

    def handle(self, *args, **options):
        username = options['username'] or input('Username [admin]: ').strip() or 'admin'
        email    = options['email']    or input('Email: ').strip()

        if options['use_env']:
            password = os.environ.get('ADMIN_PASSWORD', '')
            if not password:
                raise CommandError('ADMIN_PASSWORD env var is not set.')
            self.stdout.write('  Password read from ADMIN_PASSWORD environment variable.')
        else:
            password = getpass.getpass('Password: ')
            confirm  = getpass.getpass('Confirm password: ')
            if password != confirm:
                raise CommandError('Passwords do not match.')

        if len(password) < 8:
            raise CommandError('Password must be at least 8 characters.')

        if User.objects.filter(username=username).exists():
            self.stdout.write(
                self.style.WARNING(f'User "{username}" already exists. Updating password...')
            )
            user = User.objects.get(username=username)
            user.set_password(password)   # PBKDF2-SHA256 hash
            user.is_superuser = True
            user.is_staff     = True
            user.save()
        else:
            user = User.objects.create_superuser(
                username=username,
                email=email,
                password=password,   # Django calls set_password internally
            )

        self.stdout.write(self.style.SUCCESS(
            f'\nAdmin user "{username}" created/updated successfully.\n'
            f'  is_superuser: {user.is_superuser}\n'
            f'  is_staff:     {user.is_staff}\n'
            f'  Password hash: {user.password[:30]}... (truncated, stored securely)\n'
            f'\nLogin at: http://127.0.0.1:8000/login/\n'
            f'Analytics: http://127.0.0.1:8000/analytics/\n'
        ))
