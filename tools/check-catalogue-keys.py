"""Every entry of a server catalogue the screens translate by key has that key.

    python tools/check-catalogue-keys.py
    python tools/check-catalogue-keys.py --self-test

Some lists live on the server in English and reach the reader through a key the
screen builds from the entry: a partner scope is shown as
tt(`partners.scope.<scope>`, its English), a league scoring choice as
tt(`scoring.opt.<setting>`, ...). Add an entry on the server and forget the key,
and that one line is English on every French and Portuguese page while every
other line around it is translated, which is the hardest kind to notice.

The French and Portuguese pass (4 December 2026) found it twice in one walk:
four scopes (structure, both studio scopes, and the registrations write scope
built that day for B4) and all ten league scoring choices, which were never
keyed at all. A fault seen twice gets a catcher (owner rule R28).

Reads each catalogue from the code that owns it (Django is loaded, nothing is
written) and the en, fr and pt blocks of the frontend dictionary.
"""
import io
import os
import re
import sys

LANGS = ('en', 'fr', 'pt')
_OWN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(_OWN)
FRONTEND = os.environ.get('VENT_FRONTEND') or os.path.join(ROOT, 'V-ENT-FRONTEND')
DICTIONARY = os.path.join(FRONTEND, 'src', 'i18n', 'dictionaries.js')
KEY = re.compile(r"""^\s*['"]([^'"\n]+)['"]\s*:""", re.M)


def dictionary_keys(text):
    """{lang: set of keys} from dictionaries.js text."""
    starts = {lang: text.index('\n  %s: {' % lang) for lang in LANGS}
    order = sorted(LANGS, key=starts.get)
    out = {}
    for i, lang in enumerate(order):
        end = starts[order[i + 1]] if i + 1 < len(order) else len(text)
        out[lang] = set(KEY.findall(text[starts[lang]:end]))
    return out


def required(scopes, scoring):
    """[(catalogue, key)] every key the screens will ask for."""
    out = [('partner scopes', 'partners.scope.%s' % s) for s in scopes]
    for choice in scoring:
        base = 'scoring.opt.%s' % choice['key']
        out.append(('league scoring', base))
        if choice.get('detail'):
            out.append(('league scoring', base + '.detail'))
        for option in choice.get('options') or ():
            out.append(('league scoring', '%s.%s' % (base, option['value'])))
    return out


def faults(needed, keys):
    out = []
    for catalogue, key in needed:
        missing = [lang for lang in LANGS if key not in keys[lang]]
        if missing:
            out.append('%s: %s has no entry in %s' % (catalogue, key, ', '.join(missing)))
    return out


def catalogues():
    sys.path.insert(0, _OWN)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'vent.settings')
    import django
    django.setup()
    from vent_partners.models import SCOPES
    from vent_tournament.views_standings import _stat_choices
    return list(SCOPES), _stat_choices()


def self_test():
    dict_text = ("export const dictionaries = {\n  en: {\n    'partners.scope.a:read': 'A',\n"
                 "    'scoring.opt.x': 'X',\n    'scoring.opt.x.detail': 'D',\n    'scoring.opt.x.v1': 'V',\n  },\n"
                 "  fr: {\n    'partners.scope.a:read': 'A',\n    'scoring.opt.x': 'X',\n"
                 "    'scoring.opt.x.detail': 'D',\n    'scoring.opt.x.v1': 'V',\n  },\n"
                 "  pt: {\n    'partners.scope.a:read': 'A',\n    'scoring.opt.x': 'X',\n"
                 "    'scoring.opt.x.detail': 'D',\n  },\n};\n")
    keys = dictionary_keys(dict_text)
    scoring = [{'key': 'x', 'detail': 'D', 'options': [{'value': 'v1'}]}]
    cases = [
        ('every key present', ['a:read'], [{'key': 'x', 'detail': 'D'}], 0),
        ('a new scope with no key', ['a:read', 'b:write'], [], 1),
        ('an option missing in one language', ['a:read'], scoring, 1),
        ('a choice never keyed', [], [{'key': 'y', 'detail': 'Why'}], 2),
    ]
    failed = 0
    for label, scopes, choices, want in cases:
        got = len(faults(required(scopes, choices), keys))
        if got != want:
            failed += 1
            print('FAIL %s: %d fault(s), wanted %d' % (label, got, want))
    print('%d self-test case(s), %d failed' % (len(cases), failed))
    return 1 if failed else 0


def main():
    if '--self-test' in sys.argv:
        return self_test()
    scopes, scoring = catalogues()
    needed = required(scopes, scoring)
    found = faults(needed, dictionary_keys(io.open(DICTIONARY, encoding='utf-8').read()))
    for line in found:
        print('  ' + line)
    print('%d catalogue key(s) missing; %d checked across partner scopes and league scoring'
          % (len(found), len(needed)))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
