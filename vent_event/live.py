"""Is this event still on, asked under its lock.

Every door that takes money for an event reads the event first and opens its
transaction later. Cancelling marks the event and then refunds what it finds,
so a sale between the two was charged and never refunded. Ask here, first
thing inside the transaction: the row lock makes a cancel wait for the sale
(its refunds then include it) or makes the sale see the cancel.
"""


def hold_live(event):
    """Lock the event row; False when it was cancelled."""
    from .models import Event
    row = Event.objects.select_for_update().filter(pk=event.pk).first()
    return row is not None and row.is_active
