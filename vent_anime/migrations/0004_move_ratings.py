"""The series rating model leaves the code; its rows are already in `vent_reviews`.

State only: the empty table stays for one release so the code still serving
during a deploy does not fall over. Drop it in the next release.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('vent_anime', '0003_alter_animead_image_alter_battlecharacter_image_and_more'),
        ('vent_reviews', '0002_move_old_reviews'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name='SeriesRating')]),
    ]
