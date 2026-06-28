"""
Migration: add genre and language to Movie, with indexes.

Performance notes
-----------------
- db_index=True on genre/language creates B-tree indexes that turn
  genre__in / language__in filter queries from O(n) sequential scans
  into O(log n) index lookups — essential for 5,000+ row catalogs.
- The composite index movie_genre_lang_idx (genre, language) accelerates
  queries that filter on both dimensions simultaneously, which is the most
  common filter pattern on the movie-list page.
"""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('movies', '0001_initial'),
    ]

    operations = [
        # Add genre column with its own B-tree index
        migrations.AddField(
            model_name='movie',
            name='genre',
            field=models.CharField(
                choices=[
                    ('Action', 'Action'),
                    ('Comedy', 'Comedy'),
                    ('Drama', 'Drama'),
                    ('Horror', 'Horror'),
                    ('Romance', 'Romance'),
                    ('Thriller', 'Thriller'),
                    ('Sci-Fi', 'Sci-Fi'),
                    ('Animation', 'Animation'),
                    ('Documentary', 'Documentary'),
                    ('Other', 'Other'),
                ],
                default='Other',
                db_index=True,
                max_length=50,
            ),
        ),
        # Add language column with its own B-tree index
        migrations.AddField(
            model_name='movie',
            name='language',
            field=models.CharField(
                choices=[
                    ('Hindi', 'Hindi'),
                    ('English', 'English'),
                    ('Tamil', 'Tamil'),
                    ('Telugu', 'Telugu'),
                    ('Kannada', 'Kannada'),
                    ('Malayalam', 'Malayalam'),
                    ('Marathi', 'Marathi'),
                    ('Bengali', 'Bengali'),
                    ('Other', 'Other'),
                ],
                default='Hindi',
                db_index=True,
                max_length=50,
            ),
        ),
        # Composite index: speeds up combined genre + language filter queries.
        # Trade-off: slightly slower INSERT/UPDATE; acceptable because movie
        # catalog writes are far less frequent than reads.
        migrations.AddIndex(
            model_name='movie',
            index=models.Index(
                fields=['genre', 'language'],
                name='movie_genre_lang_idx',
            ),
        ),
    ]
