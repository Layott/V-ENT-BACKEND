"""Events priced in another currency (inbox 642, 7 December 2026).

`Event.currency` now means the currency the ticket prices are set and charged
in. Before this it was a label and the prices were naira whatever it said, so
any event already carrying another code has naira prices: it goes back to NGN,
which is what its numbers always meant. Every ticket keeps the price it was
sold at in the event's currency beside its naira value; tickets sold before
this were naira, so their local price is their naira price.
"""
from django.db import migrations, models
from django.db.models import F


def old_labels_to_naira(apps, schema_editor):
    Event = apps.get_model('vent_event', 'Event')
    Ticket = apps.get_model('vent_event', 'Ticket')
    Event.objects.exclude(currency='NGN').update(currency='NGN')
    Ticket.objects.update(price_currency='NGN', price_local=F('price_ngn'))


class Migration(migrations.Migration):

    dependencies = [
        ('vent_event', '0063_blank_currency_is_naira'),
    ]

    operations = [
        migrations.AddField(
            model_name='ticket',
            name='price_currency',
            field=models.CharField(default='NGN', max_length=3),
        ),
        migrations.AddField(
            model_name='ticket',
            name='price_local',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=10),
        ),
        migrations.RunPython(old_labels_to_naira, migrations.RunPython.noop),
    ]
