"""The short, permanent name of an overlay, for its OBS address.

CEO, inbox 679: the address of each overlay must never change and should be
short, with just the name of the overlay in it. So the name is worked out ONCE,
when the overlay is created, and stored in `TournamentOverlay.short_name`.
It is never recomputed on a rename, a file replacement, a token rotation or a
tournament rename.

This is the one place the rule lives. The migration 0092 carries a copy of
`label_for` and `pick` because a migration must not import application code;
the two must stay identical.
"""
import os

from django.utils.text import slugify

# Words that would be read as something else by a route under /overlay/<owner>/.
RESERVED = {'state'}


def label_for(name):
    """`Score bar.html` becomes `score-bar`."""
    stem = os.path.splitext(str(name or ''))[0]
    return slugify(stem)[:60] or 'overlay'


def pick(name, taken):
    """The short name for a new overlay called `name`, given the names `taken`
    by the same owner's other overlays: score-bar, score-bar-2, score-bar-3."""
    base = label_for(name)
    if base in RESERVED:
        base = base + '-overlay'
    taken = set(taken)
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        candidate = '%s-%d' % (base, n)
    return candidate
