"""
Migration: add trailer_url field to Movie.

Security note
-------------
trailer_url is stored as a raw CharField. The Movie.get_safe_embed_id()
method validates it against a regex allow-list before any embed URL is
constructed, so no unsanitised user-supplied data can reach an iframe src.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('movies', '0003_bookingemaillog'),
    ]

    operations = [
        migrations.AddField(
            model_name='movie',
            name='trailer_url',
            field=models.CharField(
                blank=True,
                default='',
                help_text=(
                    'Paste a full YouTube URL '
                    '(e.g. https://www.youtube.com/watch?v=XXXXXXXXXXX). '
                    'Other domains are rejected automatically.'
                ),
                max_length=500,
                verbose_name='YouTube Trailer URL',
            ),
        ),
    ]
