"""Every door that sells at an event asks, inside its transaction, whether the
event is still on.

Six of them read the event first and opened the transaction later. A cancel in
between refunded what it found, and the sale that followed was charged and
never came back (25 December 2026). The question is `live.hold_live(event)`,
which locks the row; a function that already holds it locked reads
`.event.is_active`.

A door is a function in vent_event that takes a deduction from a wallet or
issues tickets.

    python tools/check-selling-doors.py
    python tools/check-selling-doors.py --self-test
"""
import ast
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _sells(fn):
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, 'id', None)
        if name == '_issue':
            return True
        for kw in node.keywords:
            if kw.arg == 'type' and getattr(kw.value, 'value', None) == 'deduction':
                return True
    return False


def _asks_inside(fn):
    for block in ast.walk(fn):
        if not (isinstance(block, ast.With)
                and any('atomic' in ast.dump(i.context_expr) for i in block.items)):
            continue
        for node in ast.walk(block):
            if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'hold_live':
                return True
            if (isinstance(node, ast.Attribute) and node.attr == 'is_active'
                    and getattr(node.value, 'attr', None) == 'event'):
                return True
    return False


def faults(source, name):
    return ['%s:%d %s sells and never asks inside its transaction' % (name, fn.lineno, fn.name)
            for fn in ast.walk(ast.parse(source))
            if isinstance(fn, ast.FunctionDef) and _sells(fn) and not _asks_inside(fn)]


GOOD = '''
def buy(event):
    with transaction.atomic():
        if not hold_live(event):
            return no
        Transaction.objects.create(type='deduction')
def join(game):
    with transaction.atomic():
        if not locked.event.is_active:
            raise Off()
        Transaction.objects.create(type='deduction')
def refund(event):
    with transaction.atomic():
        Transaction.objects.create(type='refund')
'''
BAD = '''
def early(event):
    if not hold_live(event):
        return no
    with transaction.atomic():
        Transaction.objects.create(type='deduction')
def never(event):
    tickets = _issue(event)
'''


def main():
    if '--self-test' in sys.argv:
        ok = not faults(GOOD, 'good') and len(faults(BAD, 'bad')) == 2
        print('check-selling-doors self-test:', 'ok' if ok else 'BROKEN')
        return 0 if ok else 1
    found, doors = [], 0
    folder = os.path.join(HERE, 'vent_event')
    for name in sorted(os.listdir(folder)):
        if not name.endswith('.py') or name.startswith('tests'):
            continue
        with open(os.path.join(folder, name), encoding='utf-8') as handle:
            source = handle.read()
        found += faults(source, 'vent_event/' + name)
        doors += sum(1 for fn in ast.walk(ast.parse(source))
                     if isinstance(fn, ast.FunctionDef) and _sells(fn))
    for line in found:
        print('  ' + line)
    print('check-selling-doors: %d door(s), %d without the question' % (doors, len(found)))
    return 1 if found or not doors else 0


if __name__ == '__main__':
    sys.exit(main())
