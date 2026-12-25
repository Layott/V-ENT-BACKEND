"""A rehearsal copy of a live tournament, for testing every overlay end to end.

CEO and the broadcast team need to run the whole stream chain (overlays, studio,
bracket, standings) before the real event, without touching the real event.

What a rehearsal is:

* A copy of the source's SETUP, made by `duplicate.duplicate` (the one copy
  function, also behind blueprints): game, format, options, dates, artwork (the
  same stored files, no bytes copied), scoring, stages and the lines between
  them. Nothing that happened in the source is copied, and the source is only
  ever read.
* `private` visibility, which is the platform's own "hidden from the public and
  available to only users with a link": every listing and search filters on
  `is_draft=False` and `tournament_visibility in (public, protected)`, so a
  private one is never listed, searched or sitemapped, while its direct address,
  its overlay feed and its token overlays (none of which check visibility) work.
  `is_draft` is False so the console and overlays run, and registration is open.
* Entrants put in the way the organiser's "put in a new player" door does
  (views_squads._new_player): a placeholder account with no password and an
  address under `players.invalid`, named "Test Player NN". The platform has no
  entrant without an account (every registration is a team, a user or a squad),
  so this is the same path, and `delete` removes those accounts again.
* The source's uploaded overlays and studio assets re-pointed at the rehearsal:
  new rows, new tokens, the same stored files.
"""
from django.db import transaction

from vent_auth import placeholders
from vent_auth.models import Users

from . import stage_engine, stage_settings
from . import overlay_looks, production_kit
from .duplicate import TITLE_LIMIT, duplicate
from .models import (
    StudioAsset, Tournament, TournamentOverlay, TournamentRegistration, TournamentStage,
)

PREFIX = 'REHEARSAL'
HANDLE_PREFIX = 'rh_'


class RehearsalError(Exception):
    pass


def title_for(source, title=None):
    text = (title or '%s %s' % (PREFIX, source.tournament_title)).strip()
    return text[:TITLE_LIMIT]


def default_plan():
    """Stage 1: round robin, 8 groups of 4, 2 through. Stage 2: single
    elimination of 16 with a third place match."""
    return [
        dict(order=0, label='Group stage', format='round_robin', advances=2, groups=8,
             settings={}),
        dict(order=1, label='Playoffs', format='single_elimination', advances=0, groups=0,
             settings={'third_place': True}),
    ]


def _copy_simple(row, **override):
    """A new unsaved row like `row` (same stored files), with `override`."""
    values = {}
    for field in type(row)._meta.concrete_fields:
        if field.primary_key or field.name in ('created_at', 'updated_at', 'token'):
            continue
        values[field.attname] = getattr(row, field.attname)
    for name, value in override.items():
        values.pop(name + '_id', None)
        values[name] = value
    return type(row)(**values)


def _handle_tag(slug):
    import hashlib
    return hashlib.md5(slug.encode()).hexdigest()[:4]


def make(source, *, players=32, title=None, dry_run=False, out=None):
    """Make the rehearsal. Returns a dict, or the plan when `dry_run`."""
    say = out or (lambda text: None)
    if source.deleted_at:
        raise RehearsalError('The source tournament is deleted.')
    if players < 2:
        raise RehearsalError('A rehearsal needs at least 2 players.')
    overlays = list(source.overlays.all())
    assets = list(source.studio_assets.all())
    has_stages = source.stages.exists()
    name = title_for(source, title)
    if not name.upper().startswith(PREFIX):
        raise RehearsalError('The title must start with %s so it can be told from a real tournament.' % PREFIX)

    if dry_run:
        say('Would copy "%s" (%s) to "%s", private, registration open.'
            % (source.tournament_title, source.slug, name))
        say('Would put in %d players named Test Player NN (placeholder accounts, removed by --delete).' % players)
        say('Stages: %s.' % ('copied from the source (%d)' % source.stages.count() if has_stages
                             else 'none on the source, would build 8 groups of 4 into a single elimination of 16 with third place'))
        say('Would draw the first stage.')
        say('Would copy %d overlays and %d studio assets with new tokens, same files.'
            % (len(overlays), len(assets)))
        return {'dry_run': True}

    with transaction.atomic():
        copy = duplicate(source, source.tournament_creator, title=name)
        copy.tournament_visibility = 'private'
        copy.is_draft = False
        copy.status = 'registration_open'
        copy.save(update_fields=['tournament_visibility', 'is_draft', 'status'])

        stages = list(copy.stages.order_by('order', 'pk'))
        if not stages:
            for row in default_plan():
                stages.append(TournamentStage.objects.create(
                    tournament=copy, order=row['order'], label=row['label'],
                    format=row['format'], advances=row['advances'], groups=row['groups'],
                    settings=stage_settings.clean(row['format'], row['settings'])))

        tag = _handle_tag(copy.slug)
        for i in range(1, players + 1):
            user = placeholders.make('%s%s_%02d' % (HANDLE_PREFIX, tag, i), 'Test Player %02d' % i)
            TournamentRegistration.objects.create(
                tournament=copy, user=user, status='confirmed', seed=i)

        stage_engine.draw(stages[0], source.tournament_creator)

        # Assets first: the looks and kit name them by id, and the copies
        # have their own.
        asset_ids = {}
        for asset in assets:
            new_asset = _copy_simple(asset, tournament=copy, event=None)
            new_asset.save()
            asset_ids[asset.pk] = new_asset.pk
        made_overlays = []
        for overlay in overlays:
            new = _copy_simple(overlay, tournament=copy, event=None)
            new.looks = overlay_looks.remap_assets(overlay.looks or {}, asset_ids)
            new.save()
            made_overlays.append(new)
        kit = production_kit.row_of(source)
        if kit is not None and kit.data:
            production_kit.save(copy, production_kit.remap_assets(kit.data, asset_ids))

    return {'tournament': copy, 'overlays': made_overlays, 'players': players,
            'stages': stages, 'assets': len(assets)}


def urls(copy, overlays, base='https://api.v-ent.co', site='https://v-ent.co'):
    from .views_overlays import overlay_path
    return {
        'console': '%s/tournaments/%s/manage' % (site, copy.slug),
        'page': '%s/tournaments/%s' % (site, copy.slug),
        'feed': '%s/tournament/%s/overlay-feed/' % (base, copy.slug),
        'brackets': '%s/tournament/get-tournament-brackets/%s/' % (base, copy.slug),
        'overlays': [(o.name, base + overlay_path(o)) for o in overlays],
    }


def delete(slug, *, source_slug=None):
    """Remove a rehearsal completely. Hard delete: everything under it is
    cascaded and nothing outside it points at it, so a soft delete would only
    leave 32 throwaway accounts and a slug behind. Stored files are never
    removed (Django does not delete a file when its row goes, and the source
    still uses them). Returns a count summary."""
    from vent_auth.models_slughistory import SlugHistory
    from .lookup import find

    t = find(slug)
    if t is None:
        raise RehearsalError('No tournament called %s.' % slug)
    if not (t.tournament_title or '').startswith(PREFIX):
        raise RehearsalError('%s is not a rehearsal (its title does not start with %s). Refusing.'
                             % (t.slug, PREFIX))
    if source_slug and t.slug == source_slug:
        raise RehearsalError('That is the source tournament. Refusing.')
    real = (t.registrations.exclude(user__username__startswith=HANDLE_PREFIX).count())
    if real:
        raise RehearsalError('%d registrations here are not rehearsal players. Refusing.' % real)

    with transaction.atomic():
        user_ids = list(t.registrations.values_list('user_id', flat=True))
        counts = {'overlays': t.overlays.count(), 'registrations': len(user_ids),
                  'stages': t.stages.count(), 'assets': t.studio_assets.count()}
        slug_value, pk = t.slug, t.tournament_id
        t.delete()
        # Only the throwaway accounts this tool made: no password, a reserved
        # address, a handle of ours, and no registration anywhere else.
        gone = 0
        for user in Users.objects.filter(pk__in=user_ids, username__startswith=HANDLE_PREFIX):
            if (placeholders.is_placeholder(user) and placeholders.is_no_mail(user.email)
                    and not TournamentRegistration.objects.filter(user=user).exists()):
                user.delete()
                gone += 1
        counts['accounts'] = gone
        SlugHistory.objects.filter(entity_type='tournament', entity_id=pk).delete()
    return counts
