"""
Migration: create SeatReservation table.

The OneToOneField on `seat` creates a UNIQUE constraint at the DB level,
providing a second line of defence against duplicate reservations even
if the application-level select_for_update logic is bypassed (e.g. by
direct DB access).
"""
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('movies', '0005_paymentorder'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='SeatReservation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('expires_at', models.DateTimeField(db_index=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('seat', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='reservation',
                    to='movies.seat',
                )),
                ('user', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    to=settings.AUTH_USER_MODEL,
                )),
                ('payment_order', models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='seat_reservations',
                    to='movies.paymentorder',
                )),
            ],
        ),
        migrations.AddIndex(
            model_name='seatreservation',
            index=models.Index(fields=['expires_at'], name='reservation_expires_idx'),
        ),
    ]
