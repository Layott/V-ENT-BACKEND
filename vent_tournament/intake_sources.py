"""Registrations from another app's address, on a press or on a timer (B4).

CEO, 3 December 2026 (inbox 608-8): "why cant both options be available?
including APIs, and in both options it being very flexible enough to be able to
woek with all types of APIs or even anytype of export, arranged in any manner."

B3 (`intake.py`) reads a file or a paste, the organiser says which column is
which, and the rows become entrants. This is the same three steps with the list
fetched from an address instead of uploaded: the other app's export link, or
its API with whatever headers it wants. Saved as a `RegistrationSource`, the
same address is pulled again on a timer, through the same mapping, and anybody
already in is recognised and not added twice (`intake.apply`).

The address is somebody else's server, called from ours, so:
  * https only, no username or password in it, no private, loopback or
    link-local host, checked when saved and again when called
    (`vent_partners.studio_urls`, the same rule studio webhooks follow, R85);
  * no redirects followed, a timeout, and a size cap;
  * the headers usually hold the other app's key, so they are stored encrypted
    (`vent_partners.studio_secrets`, R63) and never sent back to a screen: the
    screen sees their names.
"""
import json

from django.utils import timezone

from . import intake

TIMEOUT = 15
MAX_HEADERS = 10
MAX_HEADER_VALUE = 2000
#: How often a saved source is pulled, in minutes. 0 is only when pressed.
EVERY = (0, 5, 15, 30, 60)


class SourceError(Exception):
    def __init__(self, code, field=None, **values):
        super().__init__(code)
        self.code = code
        self.field = field
        # What the refusal names (api.TOO_LARGE reads {max_mb}), published as is.
        self.values = values


def url_problem(url):
    """None when V-ENT may call this address, otherwise the code saying why not."""
    from vent_partners.studio_urls import webhook_url_problem
    if not url:
        return 'URL_REQUIRED'
    return webhook_url_problem(url)


def clean_headers(raw):
    """[{name, value}] or {name: value} as a plain dict, checked.

    A header name is letters, digits and dashes; Host and the hop headers are
    never the organiser's to set.
    """
    import re
    pairs = raw.items() if isinstance(raw, dict) else (
        ((h or {}).get('name'), (h or {}).get('value')) for h in (raw or []) if isinstance(h, dict))
    out = {}
    for name, value in pairs:
        name = str(name or '').strip()
        if not name:
            continue
        if not re.fullmatch(r'[A-Za-z0-9-]{1,60}', name) or name.lower() in (
                'host', 'content-length', 'connection', 'transfer-encoding'):
            raise SourceError('HEADER_NAME_INVALID', 'headers')
        value = str(value if value is not None else '')
        if len(value) > MAX_HEADER_VALUE or '\n' in value or '\r' in value:
            raise SourceError('HEADER_VALUE_INVALID', 'headers')
        out[name] = value
        if len(out) > MAX_HEADERS:
            raise SourceError('TOO_MANY_HEADERS', 'headers')
    return out


def lock_headers(headers):
    from vent_partners.studio_secrets import encrypt
    return encrypt(json.dumps(headers)) if headers else ''


def open_headers(locked):
    from vent_partners.studio_secrets import SecretUnreadable, decrypt
    if not locked:
        return {}
    try:
        return json.loads(decrypt(locked))
    except (SecretUnreadable, ValueError):
        raise SourceError('HEADERS_UNREADABLE') from None


def fetch(url, headers, path=''):
    """The list at an address, read the way B3 reads an upload.

    Returns intake's table ({headings, rows}). JSON with the list anywhere in
    it (`path` names where), or CSV / text with any separator.
    """
    import requests as http
    from vent_partners.studio_urls import resolves, resolves_public

    problem = url_problem(url)
    if problem:
        raise SourceError(problem, 'url')
    if not resolves_public(url):
        raise SourceError('URL_PRIVATE_HOST' if resolves(url) else 'UNREACHABLE', 'url')
    try:
        res = http.get(url, headers={'Accept': 'application/json, text/csv, */*', **(headers or {})},
                       timeout=TIMEOUT, allow_redirects=False, stream=True)
    except http.Timeout:
        raise SourceError('TIMEOUT', 'url') from None
    except http.RequestException:
        raise SourceError('UNREACHABLE', 'url') from None
    try:
        if 300 <= res.status_code < 400:
            raise SourceError('REDIRECT_NOT_FOLLOWED', 'url')
        if res.status_code in (401, 403):
            raise SourceError('SOURCE_REFUSED', 'headers')
        if not 200 <= res.status_code < 300:
            raise SourceError('SOURCE_ERROR', 'url')
        body = b''
        for chunk in res.iter_content(65536):
            body += chunk
            if len(body) > intake.MAX_BYTES:
                raise SourceError('TOO_LARGE', 'url', max_mb=intake.MAX_BYTES // 1024 // 1024)
    finally:
        res.close()
    text = body.decode(res.encoding or 'utf-8', errors='replace')
    kind = (res.headers.get('Content-Type') or '').lower()
    stripped = text.lstrip('﻿').lstrip()
    try:
        if 'json' in kind or stripped[:1] in ('{', '['):
            try:
                document = json.loads(stripped)
            except ValueError:
                raise SourceError('NOT_JSON', 'url') from None
            return intake.read_json(document, path)
        return intake.read_text(text)
    except intake.IntakeError as exc:
        raise SourceError(exc.code, 'path' if exc.code == 'LIST_NOT_FOUND' else 'url') from None


def columns_for(saved, headings):
    """The saved mapping for these headings; a heading the source did not have
    when it was saved gets B3's guess rather than being dropped."""
    guessed = intake.guess(headings)
    return {h: (saved.get(h) if saved.get(h) in intake.FIELD_KEYS else guessed.get(h, 'ignore'))
            for h in headings}


def pull(source, *, commit=True, actor=None, now=None):
    """Fetch a saved source and import it. Records the outcome on the source."""
    now = now or timezone.now()
    try:
        table = fetch(source.url, open_headers(source.headers_locked), source.list_path)
        result = intake.apply(source.tournament, table['rows'],
                              columns_for(source.columns or {}, table['headings']),
                              commit=commit, actor=actor or source.created_by)
    except (SourceError, intake.IntakeError) as exc:
        if commit:
            source.last_pulled_at = now
            source.last_result = {'at': now.isoformat(), 'error': exc.code}
            source.save(update_fields=['last_pulled_at', 'last_result'])
        raise SourceError(exc.code, getattr(exc, 'field', None)) from None
    if commit:
        source.last_pulled_at = now
        source.last_result = {'at': now.isoformat(), 'counts': result.get('counts', {})}
        source.save(update_fields=['last_pulled_at', 'last_result'])
    return result


def due(now=None):
    """Saved sources whose timer has come round, on tournaments still taking
    entries (a finished or cancelled one is never pulled into)."""
    from datetime import timedelta
    from .models import RegistrationSource
    now = now or timezone.now()
    out = []
    for source in (RegistrationSource.objects.filter(every_minutes__gt=0)
                   .select_related('tournament', 'created_by')):
        t = source.tournament
        if t.status in ('completed', 'cancelled') or t.deleted_at is not None:
            continue
        if source.last_pulled_at is None or \
                source.last_pulled_at + timedelta(minutes=source.every_minutes) <= now:
            out.append(source)
    return out


def run_due(now=None):
    """Pull every due source once. Returns (pulled, failed)."""
    pulled = failed = 0
    for source in due(now):
        try:
            pull(source, commit=True, now=now)
            pulled += 1
        except SourceError:
            failed += 1
    return pulled, failed


def row(source):
    """A saved source as the screen sees it: header NAMES, never values."""
    return {
        'id': source.id, 'name': source.name, 'url': source.url, 'list_path': source.list_path,
        'header_names': list(source.header_names or []), 'columns': source.columns or {},
        'every_minutes': source.every_minutes,
        'last_pulled_at': source.last_pulled_at, 'last_result': source.last_result or {},
    }
