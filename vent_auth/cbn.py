"""Reading the Central Bank of Nigeria's official dollar rate.

CEO, 30 December 2026 (inbox 761): "have we applied the cbn api? ... so we an be
converting at the actual market rate automartically on the website", then, asked
which rate: "CBN rate plus a margin".

The CBN has no documented API. Its own rates page reads open JSON, and the
official rate of each business day is the NFEM weighted average. The Gemini
shop has read the same address since November 2026 and these are its rules,
learnt from what that feed really sends.

This module only reads and checks. It writes nothing: `rates.py` owns the
figures. A read that is not clearly a list of rates raises, so nothing already
stored can be replaced by it. Nothing about V-ENT is sent.
"""
import json
import re
import urllib.request
from datetime import date
from decimal import Decimal

NFEM_URL = 'https://www.cbn.gov.ng/api/GetAllNFEM_RatesGRAPH'
TIMEOUT_SECONDS = 20

#: The credit the CBN's Legal page asks for wherever its figures are shown.
CREDIT_SITE = 'www.cbn.gov.ng'

#: Naira for one dollar outside this range is a missing value or a slipped
#: decimal, never a rate.
RATE_MIN = Decimal('100')
RATE_MAX = Decimal('100000')

MONTHS = ('january', 'february', 'march', 'april', 'may', 'june', 'july',
          'august', 'september', 'october', 'november', 'december')

_DAY = re.compile(r'^([A-Za-z]+)-(\d{1,2})-(\d{4})$', re.ASCII)
_RATE = re.compile(r'^\d{1,7}(?:\.\d{1,4})?$', re.ASCII)


class CbnError(Exception):
    """The CBN could not be read, or what it sent is not a list of rates."""


def day_of(text):
    """'December-29-2026' as a date; None when it is not a real day."""
    found = _DAY.match(str(text or '').strip())
    if not found or found.group(1).lower() not in MONTHS:
        return None
    try:
        return date(int(found.group(3)), MONTHS.index(found.group(1).lower()) + 1,
                    int(found.group(2)))
    except ValueError:
        return None


def rate_of(text):
    """'1390.8991' as naira for one dollar; None when it is not a rate."""
    text = str(text if text is not None else '').strip()
    if not _RATE.match(text):
        return None
    value = Decimal(text).quantize(Decimal('0.0001'))
    return value if RATE_MIN <= value <= RATE_MAX else None


def read_days(payload):
    """{day: naira for one dollar} from the CBN's answer.

    A day given twice with two different rates is left out, never guessed. An
    answer where most rows are unreadable is refused whole.
    """
    if not isinstance(payload, list) or not payload:
        raise CbnError('The CBN sent something that is not a list of rates.')
    seen, bad = {}, 0
    for row in payload:
        row = row if isinstance(row, dict) else {}
        day, rate = day_of(row.get('ratedate')), rate_of(row.get('weightedAvgRate'))
        if day is None or rate is None:
            bad += 1
            continue
        seen.setdefault(day, set()).add(rate)
    if bad * 2 > len(payload):
        raise CbnError('%d of the %d rows the CBN sent have no day and rate.' % (bad, len(payload)))
    return {day: rates.pop() for day, rates in seen.items() if len(rates) == 1}


def fetch(url=NFEM_URL, timeout=TIMEOUT_SECONDS):
    """The CBN's recent days, {day: naira for one dollar}. Raises CbnError."""
    request = urllib.request.Request(
        url, headers={'User-Agent': 'V-ENT/1.0', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read(2_000_000).decode('utf-8-sig'))
    except (OSError, ValueError) as exc:
        # URLError, HTTPError and timeouts are OSErrors; bad JSON and bad bytes
        # are ValueErrors.
        raise CbnError('The Central Bank of Nigeria could not be read.') from exc
    return read_days(payload)
