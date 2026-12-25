"""What an uploaded HTML file can be driven by, and what it cannot.

CEO, 29 August 2026: can any HTML file uploaded to V-ENT have its player images,
team logos and standings filled from a live tournament.

The honest answer has an edge, and the edge is the whole design:

**An arbitrary HTML file cannot be driven, and no amount of cleverness changes
that.** A designer hands over a file containing `<div>ALIEN X</div>`. Nothing
can know whether that is a team name, a sponsor, or a word in the artwork.
Guessing produces an overlay that rewrites the wrong text on air, which is worse
than one that does nothing.

**But the marking is trivial, and a prompt can add it.** One attribute:

    <div data-vent="team.name"></div>
    <img data-vent-src="team.logo">
    <tbody data-vent-repeat="standings">
      <tr><td data-vent="place"></td><td data-vent="name"></td><td data-vent="won"></td></tr>
    </tbody>

That is a two-minute edit on an existing design, it survives being opened in any
editor, and it is exactly the kind of change a person can ask an assistant to
make. The prompt people copy is built in `views_overlays._prompt_for`.

So an upload lands in one of three states, and this module says which:

- `marked`   - carries `data-vent` attributes. Driven by the generic runtime.
- `scripted` - defines `window.build()` and reads `window.VENT`. Driven by
               calling `build()` again on new data. More power, more work.
- `none`     - neither. It will render, and nothing on it will ever change.

The third is reported at upload with the reason, rather than accepted quietly.
An overlay that is silently static is discovered on air.
"""

import re

from . import overlay_vocabulary

MARKED = 'marked'
SCRIPTED = 'scripted'
NONE = 'none'

#: `data-vent="team.name"`, `data-vent-src="team.logo"`, `data-vent-repeat="standings"`.
_ATTR = re.compile(
    r'data-vent(?:-(?:src|repeat|attr|show))?\s*=\s*["\']([^"\']+)["\']',
    re.I)

#: An overlay that drives itself: it defines the function the runtime calls.
_BUILD = re.compile(
    r'''window\s*(?:\.\s*build|\[\s*['"]build['"]\s*\])\s*='''
    r'''|function\s+build\s*\('''
    r'''|\bbuild\s*=\s*(?:async\s*)?(?:function\b|\()''', re.I)

#: An overlay that reads what the runtime publishes: `window.VENT` (also
#: matches `window.VENTOverlay`), a bare `VENT.` read, or the bracket spelling.
_READS = re.compile(
    r'''window\s*\.\s*VENT|window\s*\[\s*['"]VENT|\bVENT\s*\.'''
    r'''|\{[^}]*\bVENT\b[^}]*\}\s*=\s*(?:window|globalThis|self)\b''')


def is_scripted(text):
    """Whether the file drives itself through the runtime's scripted route."""
    return bool(_BUILD.search(text) or _READS.search(text))

#: Things that must not be in a file served from our own domain:
#: `(pattern, what it is, whether it can reach an account, what an organiser is
#: told)`. The last part is None for the ones that cannot, and only those that
#: can are a warning: a note asking nothing of anybody is not shown (P6).
_DANGER = [
    (re.compile(r'<\s*iframe', re.I), 'an iframe', False, None),
    (re.compile(r'\bdocument\.cookie\b', re.I), 'a read of document.cookie', True,
     'This file reads the browser\'s sign-in cookies. If you did not make it, '
     'open it only from somebody you trust, or take the file off.'),
    (re.compile(r'\blocalStorage\b', re.I), 'localStorage', False, None),
    (re.compile(r'\bnavigator\.credentials\b', re.I), 'the credentials API', True,
     'This file asks the browser for saved passwords. If you did not make it, '
     'take it off and ask who did.'),
    (re.compile(r'\bXMLHttpRequest\b|\bfetch\s*\(', re.I), 'its own network calls', True,
     'This file talks to the internet on its own, and on v-ent.co it does so '
     'as whoever opens it. If you did not make it, take it off and ask who did.'),
]


def risks(text):
    """The risky things this file does, as `(what, reaches an account, advice)`."""
    return [(what, reaches, advice) for pattern, what, reaches, advice in _DANGER
            if pattern.search(text)]


def font_problems(markup):
    """Fonts this file asks for that will not arrive.

    Kept as a name because tests and callers use it, but the work lives in
    `overlay_audit`, which checks fonts alongside every other thing a file can
    get wrong silently. Two copies of "will this URL resolve" is exactly the
    shape this codebase keeps paying for.
    """
    from . import overlay_audit

    text = markup if isinstance(markup, str) else markup.decode('utf-8', 'replace')
    return [src for src in overlay_audit.FONT_SRC.findall(text)
            if overlay_audit._is_local(src)]


def inspect(markup):
    """What this file is, what it binds to, and anything worth refusing over.

    Returns `(binding, fields, warnings)`.
    """
    text = markup if isinstance(markup, str) else markup.decode('utf-8', 'replace')

    fields = sorted({m.group(1).strip() for m in _ATTR.finditer(text)})
    scripted = is_scripted(text)

    if fields:
        binding = MARKED
    elif scripted:
        binding = SCRIPTED
    else:
        binding = NONE

    warnings = []
    if binding == NONE:
        warnings.append(
            'Nothing in this file is connected yet, so it will never change. '
            'Open Settings and press "Connect to data" to choose what each '
            'part shows.')

    for what, _reaches, _advice in risks(text):
        warnings.append(
            'This file contains %s. It still works, but the overlay is '
            'served from v-ent.co, so anything it does is done as v-ent.co.'
            % what)

    return binding, fields, warnings


def unknown_fields(fields, known=None):
    """Names in the file that the runtime will not be able to fill.

    `known` is the vocabulary to judge against, for a caller that has a more
    exact one: the upload path knows whether this is a tournament or an event
    and can refuse an event name on a tournament overlay. It defaults to
    everything this module knows.

    Every caller must come through here. The upload path used to do its own
    set membership against its own list, so when `asset.<name>` was allowed
    here it went on telling people their asset names would stay empty, on the
    one screen where anybody reads that warning.
    """
    if known is None:
        known = (overlay_vocabulary.accepted(overlay_vocabulary.TOURNAMENT)
                 + overlay_vocabulary.accepted(overlay_vocabulary.EVENT))
    allowed = set(known)
    out = []
    for field in fields:
        bare = field.split('|')[0].strip()
        if bare in allowed or overlay_vocabulary.shape_of_key(bare) in allowed:
            continue
        # `asset.<name>` is whatever the organiser assigned that name to in
        # the studio, so the name half cannot be known here. A designer writes
        # `data-vent-src="asset.hero"` and the organiser decides later what
        # hero is; reporting it as undriveable at upload would be wrong, and
        # would push them to edit the file instead of uploading a picture.
        if bare.startswith('asset.') and len(bare) > len('asset.'):
            continue
        out.append(field)
    return out
