"""
Migration: create PaymentOrder table with all required indexes.
"""
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('movies', '0004_movie_trailer_url'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='PaymentOrder',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('seat_ids',              models.JSONField(help_text='List of Seat PKs selected at checkout')),
                ('amount_paise',          models.PositiveIntegerField(help_text='Total in paise (INR × 100)')),
                ('status',                models.CharField(
                    choices=[
                        ('CREATED', 'Created'), ('PAID', 'Paid'),
                        ('FAILED', 'Failed'), ('EXPIRED', 'Expired'), ('CANCELLED', 'Cancelled'),
                    ],
                    default='CREATED', db_index=True, max_length=10,
                )),
                ('idempotency_key',       models.UUIDField(unique=True)),
                ('razorpay_order_id',     models.CharField(max_length=100, unique=True)),
                ('razorpay_payment_id',   models.CharField(blank=True, db_index=True, max_length=100)),
                ('razorpay_signature',    models.CharField(blank=True, max_length=200)),
                ('created_at',            models.DateTimeField(auto_now_add=True)),
                ('paid_at',               models.DateTimeField(blank=True, null=True)),
                ('expires_at',            models.DateTimeField(blank=True, null=True)),
                ('failure_code',          models.CharField(
                    blank=True, help_text='Razorpay error code on failure', max_length=100
                )),
                ('theater', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, to='movies.theater',
                )),
                ('user', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL,
                )),
            ],
        ),
        migrations.AddIndex(
            model_name='paymentorder',
            index=models.Index(
                fields=['status', 'created_at'],
                name='pay_status_created_idx',
            ),
        ),
    ]
