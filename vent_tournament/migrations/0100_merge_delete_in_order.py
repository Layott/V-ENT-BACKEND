"""The deletes fix (inbox 698) and the production and brackets work (inbox 715
to 730) were built side by side; this joins their two lines of migrations."""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('vent_tournament', '0094_delete_in_order'),
        ('vent_tournament', '0099_bracketedit_dispute_kind'),
    ]

    operations = []
