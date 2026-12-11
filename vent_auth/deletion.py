"""Deleting rows whose keys sit inside a check constraint (inbox 698).

Django's CASCADE, on a database that cannot defer constraint checks (MySQL),
sets a NULLABLE foreign key to NULL before it deletes the row, so that
nullable keys never constrain the order of the deletes. When the key is one
half of an "exactly one of these" check constraint, that NULL breaks the check
and the whole delete rolls back with IntegrityError 3819.

CASCADE_IN_ORDER deletes the row the same way and in the same transaction, but
registers the key as a real dependency instead: the row goes before its parent
and nothing is ever written to NULL. Every nullable key named in a check
constraint uses it; `keys_nulled_under_a_check` is the catcher that holds it
(vent_auth/tests_delete_in_order.py).

Found on 11 December 2026 deleting two rehearsal copies of the Challengers
Cup (progression_one_source); sqlite defers its checks, so no test saw it.
"""
from django.db import models


def CASCADE_IN_ORDER(collector, field, sub_objs, using):
    """CASCADE that deletes the child before the parent, never nulling the key.

    Same call Django's CASCADE makes, with nullable=False so the collector
    orders the delete, and without the NULL update Django adds for databases
    that cannot defer constraint checks.
    """
    collector.collect(
        sub_objs,
        source=field.remote_field.model,
        source_attr=field.name,
        nullable=False,
        fail_on_restricted=False,
    )


def _names_in(condition):
    """Field names a Q (or lookup tuple) refers to: 'source__isnull' -> 'source'."""
    names = set()
    for child in getattr(condition, 'children', ()):
        if isinstance(child, tuple):
            names.add(child[0].split('__')[0])
        else:
            names |= _names_in(child)
    return names


def keys_nulled_under_a_check(models_list):
    """Every nullable foreign key on Django's CASCADE that a check constraint of
    its own model names, as 'app.Model.field'. Such a key is nulled before the
    delete on MySQL and the check refuses the NULL."""
    found = []
    for model in models_list:
        named = set()
        for constraint in model._meta.constraints:
            if isinstance(constraint, models.CheckConstraint):
                named |= _names_in(getattr(constraint, 'condition', None)
                                   or getattr(constraint, 'check', None))
        for name in sorted(named):
            try:
                field = model._meta.get_field(name)
            except Exception:
                continue
            remote = getattr(field, 'remote_field', None)
            if (field.many_to_one and field.null and remote is not None
                    and remote.on_delete is models.CASCADE):
                found.append('%s.%s' % (model._meta.label, name))
    return found
