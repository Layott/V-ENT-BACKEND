#!/usr/bin/env python3
"""What the hook checked is what the commit takes (4 December 2026).

The pre-commit hook runs every catcher against the WORKING TREE; the commit takes
the INDEX. Build list B10's commit was refused twice (entrant branches, display
names); both were fixed in the file, which is what the hook read, and the file was
never staged again. The commit took the first staged version and main shipped the
code the catchers had refused, with every check green.

So: a file that is staged AND changed again since staging fails here, by name.
Stage it again (or set the later change aside) and commit.

    python tools/check-staged-matches-tree.py
    python tools/check-staged-matches-tree.py --self-test
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
ROOT = os.path.dirname(BACKEND)


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    out = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, env=env)
    return [line for line in out.stdout.splitlines() if line.strip()]


def drifted(repo):
    """Files staged and then changed again."""
    staged = set(_git(repo, 'diff', '--cached', '--name-only'))
    if not staged:
        return []
    changed = set(_git(repo, 'diff', '--name-only'))
    return sorted(staged & changed)


def _repos():
    front = os.environ.get('VENT_FRONTEND') or os.path.join(ROOT, 'V-ENT-FRONTEND')
    back = os.environ.get('VENT_BACKEND') or BACKEND
    return [r for r in (back, front) if os.path.isdir(os.path.join(r, '.git')) or os.path.isfile(os.path.join(r, '.git'))]


def self_test():
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    with tempfile.TemporaryDirectory() as repo:
        run = lambda *a: subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True, env=env)
        run('init', '-q')
        run('config', 'user.email', 't@t')
        run('config', 'user.name', 't')
        path = os.path.join(repo, 'a.py')
        open(path, 'w').write('one\n')
        run('add', 'a.py')
        run('commit', '-q', '-m', 'one')
        cases = []
        open(path, 'w').write('two\n')
        run('add', 'a.py')
        cases.append(('staged and unchanged since passes', drifted(repo) == []))
        open(path, 'w').write('three\n')
        cases.append(('staged then changed again is caught', drifted(repo) == ['a.py']))
        run('add', 'a.py')
        cases.append(('staged again passes', drifted(repo) == []))
        run('reset', '-q')
        cases.append(('changed but not staged passes', drifted(repo) == []))
    failed = [name for name, ok in cases if not ok]
    for name in failed:
        print('  FAIL', name)
    print('self-test: %d of %d cases pass, %d fail' % (len(cases) - len(failed), len(cases), len(failed)))
    return 1 if failed else 0


def main():
    if '--self-test' in sys.argv:
        return self_test()
    found = []
    for repo in _repos():
        for name in drifted(repo):
            found.append('%s: %s' % (os.path.basename(repo.rstrip('/\\')), name))
    for f in found:
        print('  staged, then changed again:', f)
    print('%d file(s) where the commit would not take what the hook checked' % len(found))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
