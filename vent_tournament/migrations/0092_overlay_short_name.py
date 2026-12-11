# Permanent short overlay names (inbox 679).

import os

from django.db import migrations, models
from django.utils.text import slugify

# Copied from vent_tournament/overlay_names.py, because a migration must not
# import application code. Keep the two identical.
RESERVED = {'state'}


def label_for(name):
    stem = os.path.splitext(str(name or ''))[0]
    return slugify(stem)[:60] or 'overlay'


def pick(name, taken):
    base = label_for(name)
    if base in RESERVED:
        base = base + '-overlay'
    taken = set(taken)
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        candidate = '%s-%d' % (base, n)
    return candidate


def backfill(apps, schema_editor):
    Overlay = apps.get_model('vent_tournament', 'TournamentOverlay')
    taken = {}
    for row in Overlay.objects.order_by('id'):
        if row.short_name:
            taken.setdefault((row.tournament_id, row.event_id), set()).add(row.short_name)
    for row in Overlay.objects.filter(short_name='').order_by('id'):
        used = taken.setdefault((row.tournament_id, row.event_id), set())
        row.short_name = pick(row.name, used)
        used.add(row.short_name)
        row.save(update_fields=['short_name'])


class Migration(migrations.Migration):

    dependencies = [
        ('vent_tournament', '0091_join_welcome'),
    ]

    operations = [
        migrations.AddField(
            model_name='tournamentoverlay',
            name='short_name',
            field=models.CharField(blank=True, db_index=True, default='', max_length=64),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
