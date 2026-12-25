from django.db import migrations, models
from django.db.models import F
from django.utils import timezone

SPELLINGS = {
    'tournament_access': {'teams': 'team', 'individuals': 'individual',
                          'both': 'team_and_individual'},
    'tournament_type': {'virtual': 'online'},
}


def correct_rows(apps, schema_editor):
    """Rows stored in a client's words, and capacities held in one column of two."""
    Tournament = apps.get_model('vent_tournament', 'Tournament')
    for field, words in SPELLINGS.items():
        for sent, stored in words.items():
            Tournament.objects.filter(**{'%s__iexact' % field: sent}).update(**{field: stored})
    # `max_number_of_teams` is what the public count and the registration cap
    # read first, so it wins; a row that only had `player_size` fills it.
    Tournament.objects.filter(max_number_of_teams__gt=0).update(
        player_size=F('max_number_of_teams'))
    Tournament.objects.filter(
        models.Q(max_number_of_teams__isnull=True) | models.Q(max_number_of_teams=0),
        player_size__gt=0,
    ).update(max_number_of_teams=F('player_size'))

    # The old wizard stored 8 as the fewest whatever the places were.
    from vent_tournament.tournament_choices import format_minimum

    for row in Tournament.objects.filter(max_number_of_teams__gt=0,
                                         min_number_of_teams__gt=F('max_number_of_teams')):
        row.min_number_of_teams = min(format_minimum(row.bracket_type)[0],
                                      row.max_number_of_teams)
        row.save(update_fields=['min_number_of_teams'])


def fill_blank_dates(apps, schema_editor):
    """The way back: the date columns go NOT NULL again, and a draft saved with a
    name only has neither."""
    Tournament = apps.get_model('vent_tournament', 'Tournament')
    now = timezone.now()
    for field in ('start_date_and_time', 'end_date_and_time'):
        Tournament.objects.filter(**{'%s__isnull' % field: True}).update(**{field: now})


class Migration(migrations.Migration):

    dependencies = [
        ('vent_tournament', '0096_prod715_pp_on_program'),
    ]

    operations = [
        migrations.AlterField(
            model_name='tournament',
            name='start_date_and_time',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='tournament',
            name='end_date_and_time',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='tournament',
            name='wizard_answers',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.RunPython(correct_rows, fill_blank_dates),
    ]
