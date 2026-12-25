"""Fix it for the model, not for the one record that was reported.

    CEO, 2 September 2026: "WHEN I SEND YOU BUGS TO FIX YOU DONT JUST FIX IT
    FOR THAT EVENT, YOU ENSURE IT IS FIXED FOR THAT MODEL AND OTHER MODELS
    INVOLVED SO THAT OTHER VENTS OR TOURNAMENTS OR PARTS OF THE WEBSITE WONT BE
    FACING THE SAME ISSUE AGAIN. MAKE THIS A RULE AND BUILD A CATCHER FOR IT."

Every one of these was reported against a single record and was really a fault
in a whole surface:

    "0/32 slots"          the edit endpoint ignored eight wizard fields, on
                          every tournament ever continued from a draft
    "no image or badge"   the organiser was described by a hand-built dict, on
                          every tournament page
    "upload not working"  a ref that was never attached, in BOTH wizards
    "no shorten option"   short links existed for events and not tournaments
    "tie breaker for
     battle royale"       the whole catalogue was sent to every game
    "0/64"                a flat cap unrelated to the tournament

The shape is always the same: **two surfaces that should behave alike, and one
of them was built and the other forgotten.** Usually events and tournaments,
because they are the two things V-ENT runs and they are written separately.

So this checks pairs. Each row is one capability that must exist on BOTH sides.
If a probe matches on one side and not the other, the capability was built once
and the other half is the next bug report.

    python tools/check-parity.py

It cannot prove two implementations behave identically - only a test does that.
What it catches is the case that keeps happening: built here, missing there.
"""
import os
import re
import sys


def _workspace_root():
    """The directory holding V-ENT-BACKEND and V-ENT-FRONTEND.

    Walked for rather than computed from a fixed number of `dirname` calls, so
    this file works whether it sits in the workspace `tools/` or inside the
    backend repo's. It lives in the repo because the workspace root is not
    version controlled, and a checker that exists on one machine only is not a
    rule anybody else is held to.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    while True:
        if os.path.isdir(os.path.join(here, 'V-ENT-FRONTEND')):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        here = parent


ROOT = _workspace_root()

BACKEND = (os.environ.get('VENT_BACKEND') or os.path.join(ROOT, 'V-ENT-BACKEND'))
# The frontend being committed when the hook names it (VENT_FRONTEND), else
# the main checkout, for the same reason as BACKEND above (P8, 17 October 2026).
FRONTEND = (os.environ.get('VENT_FRONTEND') or os.path.join(ROOT, 'V-ENT-FRONTEND'))


def read(*parts):
    path = os.path.join(*parts)
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8', errors='replace') as handle:
        return handle.read()


def present(text, pattern):
    return text is not None and re.search(pattern, text) is not None


# (capability, why it matters, left label, left probe, right label, right probe)
# A probe is (path relative to its repo, regex).
PAIRS = [
    (
        'a venue can be allowed to show a private one',
        'Inbox 651: a venue reads only public records without a grant.',
        'event', (FRONTEND, 'src/app/events/edit-event/page.js', r'<VenueShows'),
        'tournament', (FRONTEND, 'src/app/tournaments/edit-tournament/page.js',
                       r'<VenueShows'),
    ),
    (
        'a soft delete endpoint',
        'The organiser can remove it and an admin can put it back.',
        'event', (BACKEND, 'vent_event/views_delete.py', r'def delete_event'),
        'tournament', (BACKEND, 'vent_tournament/views_delete.py',
                       r'def delete_tournament'),
    ),
    (
        'an admin restore endpoint',
        'A delete with no restore is a delete, whatever it is called.',
        'event', (BACKEND, 'vent_event/views_delete.py', r'def restore_event'),
        'tournament', (BACKEND, 'vent_tournament/views_delete.py',
                       r'def restore_tournament'),
    ),
    (
        'soft delete is tested',
        'The refusals are the whole feature: paid seats and a second ask.',
        'event', (BACKEND, 'vent_event/tests_soft_delete.py', r'PAID_ENTRANTS'),
        'tournament', (BACKEND, 'vent_tournament/tests_soft_delete.py',
                       r'PAID_ENTRANTS'),
    ),
    (
        'deleted has a bucket in the admin console',
        'A row belonging to no tab has vanished, not been filtered.',
        'event', (FRONTEND, 'src/app/(admin)/admin/events/page.js', r"'deleted'"),
        'tournament', (FRONTEND, 'src/app/(admin)/admin/tournaments/page.js',
                       r"'deleted'"),
    ),
    (
        'the organiser can delete from their own list',
        'An endpoint with no control is the same as no feature.',
        'event', (FRONTEND, 'src/app/events/my-events/page.js', r'/delete/'),
        'tournament', (FRONTEND, 'src/app/tournaments/my-tournaments/page.js',
                       r'/delete/'),
    ),
    (
        'short links',
        'A long address is worth shortening whatever it points at.',
        'event', (BACKEND, 'vent_event/urls.py', r'short-links'),
        'tournament', (BACKEND, 'vent_tournament/urls.py', r'short-links'),
    ),
    (
        'the share card can shorten',
        'The button only appears when a screen hands ShareCard a shorten fn.',
        'event', (FRONTEND, 'src/app/events/view-event/page.js', r'shorten='),
        'tournament', (FRONTEND, 'src/app/tournaments/view-tournament/page.js',
                       r'shorten='),
    ),
    (
        'an edit screen exists',
        'An endpoint nothing calls is the same as the thing being uneditable.',
        'event', (FRONTEND, 'src/app/events/edit-event/page.js', r'.'),
        'tournament', (FRONTEND, 'src/app/tournaments/edit-tournament/page.js',
                       r'.'),
    ),
    (
        'a write-once audit test',
        'Catches any column settable at creation and frozen afterwards.',
        'event', (BACKEND, 'vent_event/tests_availability_agreement.py',
                  r'write_once|deliberately_fixed'),
        'tournament', (BACKEND, 'vent_tournament/tests_edit_everything.py',
                       r'never_editable|deliberately fixed|editable_here'),
    ),
    (
        'the game can be changed after creation',
        'Picking the wrong game once should not mean building it again.',
        'event', (BACKEND, 'vent_event/views.py', r"'game' in data"),
        'tournament', (BACKEND, 'vent_tournament/views.py',
                       r"'tournament_game' in request\.data"),
    ),
    (
        'the console tab comes from the URL',
        'Otherwise nothing can deep-link into it and a reload loses the tab.',
        'event', (FRONTEND, 'src/app/events/manage/page.js',
                  r"searchParams\.get\('tab'\)"),
        'tournament', (FRONTEND, 'src/app/tournaments/manage/page.js',
                       r"searchParams\.get\('tab'\)"),
    ),
    (
        'people are described by the shared shape',
        'Hand-built person dicts lose the avatar and the founder badge.',
        'community', (BACKEND, 'vent_auth/views_community.py', r'def _person'),
        'tournament', (BACKEND, 'vent_tournament/views.py',
                       r'import _person|_person\(request'),
    ),
    (
        'a sponsor logo can be uploaded in the wizard',
        'A hidden input with no ref throws on click and does nothing.',
        # Aimed at the LIVE wizards. It used to point at
        # create-event-component/sponsors-links/sponsors/Sponsors.js, which
        # nothing under src/app imports: the live event wizard is
        # app/events/create-event/page.js and it uses ImageUpload, so there is
        # no bare input to attach a ref to and never was. This row reported
        # MISSING for weeks against a file nobody runs, which is how a checker
        # stops being read.
        'tournament wizard',
        (FRONTEND,
         'src/components/create-tournament-component/sponsors-links/sponsors/Sponsors.js',
         r'ref=\{el|ImageUpload'),
        'event wizard',
        (FRONTEND, 'src/app/events/create-event/page.js', r'ImageUpload'),
    ),
    (
        'the run of show is offered on both consoles',
        'A production document built for one of the two is half a feature.',
        'event', (FRONTEND, 'src/app/events/manage/page.js',
                  r"tab === 'run-of-show'"),
        'tournament', (FRONTEND, 'src/app/tournaments/manage/page.js',
                       r"(?:tab|shown) === 'run-of-show'"),
    ),
    (
        'the run of show has a public page on both',
        'The address people share has to exist for an event and a tournament.',
        'event', (FRONTEND, 'src/app/events/[slug]/run-of-show/page.js',
                  r'RunOfShowScreen'),
        'tournament', (FRONTEND, 'src/app/tournaments/[slug]/run-of-show/page.js',
                       r'RunOfShowScreen'),
    ),
    (
        'the run of show routes are mounted on both',
        'Six routes on one side and none on the other is the usual shape.',
        'event', (BACKEND, 'vent_event/urls.py', r'run-of-show/import/'),
        'tournament', (BACKEND, 'vent_tournament/urls.py', r'run-of-show/import/'),
    ),
    (
        'text layers on an uploaded overlay are mounted on both',
        'Text on an overlay for one of the two things V-ENT runs is half a feature.',
        'event', (BACKEND, 'vent_event/urls.py',
                  r'overlays/<int:overlay_id>/layers/'),
        'tournament', (BACKEND, 'vent_tournament/urls.py',
                       r'overlays/<int:overlay_id>/layers/'),
    ),
    (
        'text layers on a studio graphic are mounted on both',
        'An event broadcast has captions exactly as a tournament does.',
        'event', (BACKEND, 'vent_event/urls.py', r'event_element_layers'),
        'tournament', (BACKEND, 'vent_tournament/urls.py',
                       r'tournament_element_layers'),
    ),
    (
        'an uploaded overlay can be moved on both sides',
        'The Sits control reached the studio graphics only until 4 September. '
        'An event broadcast has a lower third that has to clear a bug in the '
        'corner exactly as a tournament does.',
        'event', (BACKEND, 'vent_tournament/views_overlays.py',
                  r"def event_overlay_detail"),
        'tournament', (BACKEND, 'vent_tournament/views_overlays.py',
                       r"def overlay_detail"),
    ),
    (
        'an uploaded overlay can be wired to data on both sides',
        'An organiser could upload an event design and had nowhere to connect '
        'it, with no sentence saying why (production audit, finding 20).',
        'event', (BACKEND, 'vent_event/urls.py',
                  r'overlays/<int:overlay_id>/bindings/'),
        'tournament', (BACKEND, 'vent_tournament/urls.py',
                       r'overlays/<int:overlay_id>/bindings/'),
    ),
    (
        'the payload says which organisation runs this',
        'A column both endpoints accept and no payload reports is a column no '
        'screen can show, which is how the organisation field sat unused on '
        'both sides for weeks. CEO, 4 September: "how to add events or '
        'tournaments to an organization? i dont see that path".',
        'event', (BACKEND, 'vent_event/views_promos.py', r"'organization': \("),
        'tournament', (BACKEND, 'vent_tournament/views.py',
                       r'"organization": organization'),
    ),
    # CEO, 13 September 2026: tournaments pay organisers a share of entries,
    # the way events pay them their ticket sales. Both go through one ledger;
    # these three rows are the doors that must exist on both sides.
    (
        'the organiser can read what it earned',
        'A ledger with no earnings endpoint is money nobody can see.',
        'event', (BACKEND, 'vent_event/views_ledger.py', r'def earnings'),
        'tournament', (BACKEND, 'vent_tournament/views_money.py', r'def earnings'),
    ),
    (
        'the organiser can be paid out',
        'A settlement run on one side only leaves the other side owed for ever.',
        'event', (BACKEND, 'vent_event/views_ledger.py', r'def settle'),
        'tournament', (BACKEND, 'vent_tournament/views_money.py', r'def settle'),
    ),
    (
        'the organiser chooses who bears the fee, on a screen',
        'The same choice an event has: absorb it, or the buyer pays it on top.',
        'event', (FRONTEND, 'src/app/events/manage/page.js', r"'manage\.feeOnMe'"),
        'tournament', (FRONTEND, 'src/components/tournament-manage/MoneyPanel.js',
                       r"'manage\.feeOnMe'"),
    ),
    (
        'a screen can set the organisation',
        'The event console has a picker and the tournament edit screen has one. '
        'Built on one side only is what this checker exists for.',
        'event', (FRONTEND, 'src/app/events/manage/page.js', r'saveOrganization'),
        'tournament', (FRONTEND, 'src/app/tournaments/edit-tournament/page.js',
                       r"set\('organization'"),
    ),

    # Three rows from the control-level walk of 18 September 2026, each a
    # WRITER built without its READER: the organiser's side existed and the
    # side that has to obey it did not. The pair is organiser vs the door
    # that reads what they set.
    (
        'promo codes reach the till',
        'The organiser created, scoped and limited codes for two weeks and no '
        'purchase ever read one: a code printed on a flyer did nothing.',
        'organiser', (BACKEND, 'vent_event/views_promos.py', r'def event_promos'),
        'the till', (BACKEND, 'vent_event/views_tickets.py', r'promos\.resolve|_promos\.resolve'),
    ),
    (
        'stall approval decides something',
        'The pitch said "the organiser approves each one" and a pending stall '
        'was listed and took orders; the approval decided nothing.',
        'organiser', (BACKEND, 'vent_event/views_vendor_review.py', r'def decide_stall'),
        'the public list', (BACKEND, 'vent_event/views_vendors.py', r'OPEN_STATUSES'),
    ),
    (
        'a returned seat is offered to the queue at every door',
        'The queue was offered a place only when somebody LEFT the queue; a '
        'voided ticket, a released hold, a raised allocation offered nobody.',
        'the admin void', (BACKEND, 'vent_auth/views_admin_events.py', r'capacity_changed'),
        'the tier editor', (BACKEND, 'vent_event/views_tiers.py', r'capacity_changed'),
    ),
    (
        'the organiser can cancel, and cancelling refunds the people who paid',
        'CEO, 18 September 2026: "if an event is cancelled then refunds must '
        'happen." A tournament cancel refunded entry fees for weeks while an '
        'event had no organiser cancel at all and the admin cancel refunded nobody.',
        'event', (BACKEND, 'vent_event/views_delete.py', r'def cancel_event[\s\S]*refund_event'),
        'tournament', (BACKEND, 'vent_tournament/views_bracket.py', r'def cancel_tournament[\s\S]*refund_entry\('),
    ),

    # P8, approved sites (design 14c): an event's tickets and a tournament's
    # widgets are one embed feature, so locking them to the organiser's own
    # websites, and counting views per website, exist on both or on neither.
    (
        'approved sites are offered on both consoles',
        'Locking embeds to proven websites built for one kind of record is the '
        'other kind framable by anybody, with nothing on its console to say so.',
        'event', (FRONTEND, 'src/components/event-site/EventSitePanel.js', r'<ApprovedSites kind="event"'),
        'tournament', (FRONTEND, 'src/components/embed-sites/TournamentEmbedPanel.js',
                       r'<ApprovedSites kind="tournament"'),
    ),
    (
        'an embed counts its views per website',
        'Views per website on one console and an empty list on the other reads '
        'as nobody having embedded it.',
        'event', (FRONTEND, 'src/components/embed/EmbedEvent.js', r'<EmbedFrame kind="event"'),
        'tournament', (FRONTEND, 'src/components/embed/EmbedTournament.js', r'<EmbedFrame kind="tournament"'),
    ),
]


def main():
    problems = []
    checked = 0

    for name, why, left_label, left, right_label, right in PAIRS:
        left_text = read(left[0], left[1])
        right_text = read(right[0], right[1])
        left_has = present(left_text, left[2])
        right_has = present(right_text, right[2])
        checked += 1

        if left_has == right_has:
            continue

        have, lack = ((left_label, right_label) if left_has
                      else (right_label, left_label))
        missing = right if left_has else left
        problems.append({
            'name': name, 'why': why, 'have': have, 'lack': lack,
            'where': os.path.relpath(os.path.join(missing[0], missing[1]), ROOT),
        })

    for p in problems:
        print('MISSING  %s' % p['name'])
        print('  built for %s, not for %s' % (p['have'], p['lack']))
        print('  %s' % p['why'])
        print('  looked in %s' % p['where'].replace(os.sep, '/'))
        print('')

    print('%d capability pairs checked, %d built on one side only'
          % (checked, len(problems)))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
