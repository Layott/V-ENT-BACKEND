from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vent_tournament', '0095_prod715_p5_studio_key'),
    ]

    operations = [
        migrations.AddField(
            model_name='tournamentoverlay',
            name='on_program',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='tournamentoverlay',
            name='on_program_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='broadcastelement',
            name='on_air_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
