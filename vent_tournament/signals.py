"""Signal wiring for the tournament app.

The BracketMatch post_save receiver is the single hook that turns *any* match
completion into a bracket advance - including completions triggered by the
vent_auth admin views (override score / resolve dispute), which we must not edit.
"""
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import BracketEdit, BracketMatch, Tournament, TournamentStage, TournamentStation
from .services.advance import handle_match_saved


@receiver(post_save, sender=BracketMatch, dispatch_uid='vent_tournament_bracketmatch_advance')
def bracket_match_post_save(sender, instance, created, **kwargs):
    handle_match_saved(sender, instance, created, **kwargs)


def house_told(sender, instance, **kwargs):
    """Inbox 757: a connected game house's system hears of a change at once."""
    from vent_partners import house_links
    house_links.touched(instance.tournament_id)


# A result taken back and most other edits write many matches at once, which
# sends no signal; each leaves a BracketEdit, which does.
for _model in (Tournament, BracketMatch, BracketEdit, TournamentStage, TournamentStation):
    post_save.connect(house_told, sender=_model, dispatch_uid='house_told_save_%s' % _model.__name__)
    post_delete.connect(house_told, sender=_model, dispatch_uid='house_told_delete_%s' % _model.__name__)
