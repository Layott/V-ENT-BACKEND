"""Every place coins leave a wallet is either behind the wallet PIN or says why not.

Inbox 636, 4 December 2026. The CEO, on the PIN settings now saves: "it should
also be what is actually used for payments and it work severywhere
necessaary". The audit found three doors that moved a person's coins with no
PIN (buying Premium, a subscription's first wallet charge, a prize-pool top-up),
beside the shared wallets that once took no PIN and a `pin=None` that once
meant "no check". A PIN hole is found twice; this holds it.

It reads every function in the backend (tests and migrations aside) that takes
coins out of a wallet: `wallet_balance -= ...`, a `.debit(...)` call, or
`_collect_from_wallet(...)`. Each must be listed in tools/coin-doors.json with
its reason, one of:

    pin: <the door that asks the PIN, and the test that proves it>
    system: <why no person is there to type one (renewal, refund, settlement)>

An unlisted function fails, so a new way for coins to leave is decided before
it ships. A listed one that no longer exists fails too, so the list stays true.

    python tools/check-pin-doors.py              the check
    python tools/check-pin-doors.py --self-test  proves it both ways
    python tools/check-pin-doors.py --list       every function found
"""
import ast
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REGISTRY = os.path.join(HERE, 'coin-doors.json')
SKIP_DIRS = {'venv', '.venv', 'node_modules', 'migrations', '__pycache__', '.git', 'tools',
             'media', 'static', 'staticfiles'}
REASONS = ('pin:', 'system:')


def _takes_coins(node):
    """True when this function body takes coins out of a wallet."""
    for sub in ast.walk(node):
        if (isinstance(sub, ast.AugAssign) and isinstance(sub.op, ast.Sub)
                and isinstance(sub.target, ast.Attribute) and sub.target.attr == 'wallet_balance'):
            return True
        if isinstance(sub, ast.Call):
            f = sub.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')
            if name in ('debit', '_collect_from_wallet'):
                return True
    return False


def found_in(source, label):
    """`label::function` for each function in `source` that takes coins."""
    tree = ast.parse(source)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # The innermost function that does it is the one named, so a
            # helper nested in a view is listed as itself.
            inner = [n for n in ast.walk(node) if n is not node
                     and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            if _takes_coins(node) and not any(_takes_coins(n) for n in inner):
                out.append('%s::%s' % (label, node.name))
    return sorted(set(out))


def scan():
    found = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith('.')]
        for name in files:
            if not name.endswith('.py') or name.startswith('tests') or name == 'tests.py':
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, ROOT).replace(os.sep, '/')
            try:
                source = open(path, encoding='utf-8').read()
            except (OSError, UnicodeDecodeError):
                continue
            if 'wallet_balance' not in source and 'debit' not in source:
                continue
            found.extend(found_in(source, rel))
    return sorted(found)


def judge(found, registry):
    """(unlisted, stale, bad_reasons)."""
    unlisted = [k for k in found if k not in registry]
    stale = [k for k in registry if k not in found]
    bad = [k for k, why in registry.items()
           if not isinstance(why, str) or not why.startswith(REASONS) or len(why) < 12]
    return unlisted, stale, bad


def self_test():
    cases = [
        ('a debit by hand is found',
         'def buy(w):\n    w.wallet_balance -= 5\n', ['f.py::buy']),
        ('a service debit is found',
         'def pay(w):\n    wallet_service.debit(w, 5, tx_type="x", description="y")\n', ['f.py::pay']),
        ('a credit is not a debit',
         'def topup(w):\n    w.wallet_balance += 5\n', []),
        ('the innermost function is named',
         'def view(r):\n    def charge(w):\n        w.wallet_balance -= 1\n    return charge\n',
         ['f.py::charge']),
        ('a subscription wallet charge is found',
         'def attempt(u):\n    ok = _collect_from_wallet(u, 5, "m")\n', ['f.py::attempt']),
    ]
    failed = 0
    for name, source, want in cases:
        got = found_in(source, 'f.py')
        if got != want:
            failed += 1
            print('FAIL %s: got %s, want %s' % (name, got, want))
    registry = {'f.py::buy': 'pin: views.buy asks it (tests_x)', 'f.py::gone': 'system: refund'}
    unlisted, stale, bad = judge(['f.py::buy', 'f.py::new'], registry)
    if (unlisted, stale, bad) != (['f.py::new'], ['f.py::gone'], []):
        failed += 1
        print('FAIL judge: %s %s %s' % (unlisted, stale, bad))
    if judge([], {'f.py::x': 'because'})[2] != ['f.py::x']:
        failed += 1
        print('FAIL a reason with no pin: or system: is refused')
    print('%d of %d self-test case(s) failed' % (failed, len(cases) + 2))
    return 1 if failed else 0


def main(argv):
    if '--self-test' in argv:
        return self_test()
    found = scan()
    if '--list' in argv:
        print('\n'.join(found))
        return 0
    registry = json.load(open(REGISTRY, encoding='utf-8'))
    unlisted, stale, bad = judge(found, registry)
    for k in unlisted:
        print('UNLISTED %s: coins leave a wallet here. Ask the PIN at its door, or list it in '
              'tools/coin-doors.json with "system: <why nobody types one>".' % k)
    for k in stale:
        print('STALE %s: listed in tools/coin-doors.json but no longer found.' % k)
    for k in bad:
        print('REASON %s: start the reason with "pin:" or "system:" and say it.' % k)
    problems = len(unlisted) + len(stale) + len(bad)
    print('%d place(s) coins leave a wallet, %d unlisted or stale' % (len(found), problems))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
