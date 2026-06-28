"""
Migration: create BookingEmailLog table.

This table persists every email confirmation attempt so that:
  - Failed deliveries can be audited in the Django admin
  - The retry management command can re-dispatch FAILED rows
  - Delivery history survives server restarts (unlike an in-memory queue)
"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('movies', '0002_movie_genre_language'),
    ]

    operations = [
        migrations.CreateModel(
            name='BookingEmailLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('recipient_email', models.EmailField(max_length=254)),
                ('status', models.CharField(
                    choices=[('PENDING', 'Pending'), ('SENT', 'Sent'), ('FAILED', 'Failed')],
                    default='PENDING',
                    db_index=True,
                    max_length=10,
                )),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('last_attempted_at', models.DateTimeField(blank=True, null=True)),
                ('sent_at', models.DateTimeField(blank=True, null=True)),
                ('error_message', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('booking', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='email_log',
                    to='movies.booking',
                )),
            ],
        ),
    ]
