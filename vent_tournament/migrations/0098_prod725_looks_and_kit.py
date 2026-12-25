import django.db.models.deletion
from django.db import migrations, models

COLOURS = (('primary', 'Main colour'), ('secondary', 'Second colour'), ('text', 'Text colour'))
FONTS = (('font_primary', 'Headlines'), ('font_secondary', 'Body text'))
PICTURES = ('logo', 'logo_secondary')


def _newest_styles(apps):
    """(field, owner id, newest session) for every tournament and event that has
    had a broadcast."""
    Session = apps.get_model('vent_tournament', 'BroadcastSession')
    seen = set()
    for row in Session.objects.order_by('-started_at', '-id').iterator():
        field = 'tournament_id' if row.tournament_id else 'event_id'
        owner = getattr(row, field)
        if owner is None or (field, owner) in seen:
            continue
        seen.add((field, owner))
        yield field, owner, row


def seed_kits(apps, schema_editor):
    """Each kit starts from the newest broadcast's style (the style was carried
    from broadcast to broadcast until now)."""
    Kit = apps.get_model('vent_tournament', 'ProductionKit')
    for field, owner, session in _newest_styles(apps):
        style = session.style or {}
        if not style or Kit.objects.filter(**{field: owner}).exists():
            continue
        data = {
            'colours': [{'key': k, 'name': n, 'value': style.get(k, '')} for k, n in COLOURS],
            'fonts': [{'key': k, 'name': n, 'value': style.get(k, '')} for k, n in FONTS],
            'logos': {k: style.get(k, '') for k in PICTURES},
        }
        Kit.objects.create(data=data, **{field: owner})


def unseed_kits(apps, schema_editor):
    """Backwards: each kit's fixed entries go back onto the newest session, which
    is where the old code reads them."""
    Kit = apps.get_model('vent_tournament', 'ProductionKit')
    for field, owner, session in _newest_styles(apps):
        kit = Kit.objects.filter(**{field: owner}).first()
        if kit is None or not kit.data:
            continue
        values = {e['key']: e['value'] for g in ('colours', 'fonts') for e in kit.data.get(g, [])}
        values.update(kit.data.get('logos') or {})
        wanted = [k for k, _ in COLOURS + FONTS] + list(PICTURES)
        session.style = {k: values[k] for k in wanted if values.get(k)}
        session.save(update_fields=['style'])


class Migration(migrations.Migration):

    dependencies = [
        ('vent_tournament', '0097_wizard_answers_and_one_spelling'),
        ('vent_event', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='tournamentoverlay',
            name='looks',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.CreateModel(
            name='ProductionKit',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('data', models.JSONField(blank=True, default=dict)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('event', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='production_kit', to='vent_event.event')),
                ('tournament', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='production_kit', to='vent_tournament.tournament')),
            ],
        ),
        migrations.RunPython(seed_kits, unseed_kits),
    ]
