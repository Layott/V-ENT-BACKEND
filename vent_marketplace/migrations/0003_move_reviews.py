"""The marketplace review model leaves the code; its rows are already in `vent_reviews`.

State only: the empty table stays for one release so the code still serving
during a deploy does not fall over. Drop it in the next release.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('vent_marketplace', '0002_alter_listingmedia_file'),
        ('vent_reviews', '0002_move_old_reviews'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name='Review')]),
    ]
