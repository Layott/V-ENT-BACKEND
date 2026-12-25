"""The library of ready overlays. `catalogue` is the one list."""
import json
import os
from functools import lru_cache

from . import catalogue

__all__ = ['catalogue', 'sample_feed', 'SAMPLE_FILE']

#: One of everything in the feed's own shape, for the editor before there is a
#: match. Written by `tests_overlay_sample`, never by hand.
SAMPLE_FILE = os.path.join(os.path.dirname(__file__), 'sample_feed.json')


@lru_cache(maxsize=2)
def sample_feed(kind):
    with open(SAMPLE_FILE, encoding='utf-8') as f:
        return json.load(f)[kind]
