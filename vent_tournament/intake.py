"""Registrations from anybody else's list: a file, a paste, and later an API.

CEO, 3 December 2026 (inbox 608-8), on how players registered elsewhere get into
a V-ENT bracket: "why cant both options be available? including APIs, and in
both options it being very flexible enough to be able to woek with all types of
APIs or even anytype of export, arranged in any manner."

So nothing here assumes a shape. Three steps, the same for every source:

1. **read**: whatever arrived (CSV with any separator, text pasted from a sheet,
   an Excel file, JSON with the list anywhere inside it) becomes headings and
   rows of text. `read_text`, `read_file`, and `read_json` for the API later.
2. **map**: the organiser says which heading is which field. `guess` offers a
   first answer from the headings; the organiser's answer is what counts, and
   it can be saved (`RegistrationIntakeMapping`) for the next file of that shape.
3. **apply**: each row becomes an entrant, or says why not. `apply` with
   `commit=False` is the preview and writes nothing; the same function with
   `commit=True` is the import, so the preview cannot promise what the import
   then does differently.

This module owns what the fields are (`FIELDS`) and how a row becomes an
entrant. The views only carry requests in and answers out.
"""
import csv
import io
import json
import re

from django.db import transaction

#: Every field a column can be pointed at, in the order the screen offers them.
#: (key, English label, what it does). The labels are the screen's fallback;
#: the screen translates them by key.
FIELDS = [
    ('gamer_tag', 'Gamer tag', 'The name the player plays under. Becomes the username of a new account'),
    ('username', 'V-ENT username', 'An account that already exists on V-ENT'),
    ('full_name', 'Full name', 'The person\'s name'),
    ('first_name', 'First name', 'Joined with the last name into the full name'),
    ('last_name', 'Last name', 'Joined with the first name into the full name'),
    ('email', 'Email', 'Finds their account, or lets them claim the new one later'),
    ('phone', 'Phone', 'Kept for the organiser only'),
    ('photo', 'Photo link', 'A link to their picture, kept with the entry'),
    ('team', 'Team or club', 'Who they play for, kept with the entry'),
    ('seed', 'Seed', 'A number: 1 is the top seed'),
    ('paid', 'Paid', 'Yes, true, 1 or paid marks the entry fee as paid'),
    ('keep', 'Keep as a note', 'Kept with the entry for the organiser, under its heading'),
    ('ignore', 'Leave out', 'Not kept'),
]
FIELD_KEYS = [key for key, _label, _why in FIELDS]

#: Limits, so a wrong file is refused with a reason instead of tying up a worker.
MAX_ROWS = 2000
MAX_COLUMNS = 60
MAX_BYTES = 5 * 1024 * 1024
MAX_CELL = 500

#: Headings as they are commonly written, folded to letters and digits.
_GUESSES = {
    'gamer_tag': ['gamertag', 'tag', 'ign', 'ingamename', 'ingame', 'psn', 'psnid', 'psnname',
                  'eaid', 'eafcid', 'gamerid', 'gamername', 'handle', 'nickname', 'nick', 'playertag'],
    'username': ['ventusername', 'ventuser', 'username', 'ventid', 'ventaccount'],
    'full_name': ['name', 'fullname', 'playername', 'participant', 'participantname', 'player'],
    'first_name': ['firstname', 'givenname', 'forename'],
    'last_name': ['lastname', 'surname', 'familyname'],
    'email': ['email', 'emailaddress', 'mail', 'eaddress'],
    'phone': ['phone', 'phonenumber', 'whatsapp', 'whatsappnumber', 'mobile', 'mobilenumber', 'tel',
              'telephone', 'contact', 'contactnumber'],
    'photo': ['photo', 'picture', 'image', 'avatar', 'photourl', 'pictureurl', 'imageurl', 'headshot',
              'profilepicture', 'pic'],
    'team': ['team', 'club', 'org', 'organisation', 'organization', 'clan', 'squad', 'teamname'],
    'seed': ['seed', 'seeding', 'rank', 'ranking'],
    'paid': ['paid', 'haspaid', 'feepaid', 'payment', 'paymentstatus', 'entryfeepaid'],
}

TRUE_WORDS = {'yes', 'y', 'true', '1', 'paid', 'confirmed', 'done', 'ok', 'x'}


class IntakeError(Exception):
    """A list that cannot be read. `code` is what the screen translates."""

    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _fold(text):
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def _cell(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()[:MAX_CELL]


def _headed(headings, rows):
    """Headings made unique and non-empty, rows padded to them, empty rows gone."""
    seen = {}
    named = []
    for index, heading in enumerate(headings, start=1):
        text = _cell(heading) or 'Column %d' % index
        if text in seen:
            seen[text] += 1
            text = '%s (%d)' % (text, seen[text])
        else:
            seen[text] = 1
        named.append(text)
    if len(named) > MAX_COLUMNS:
        raise IntakeError('TOO_MANY_COLUMNS')
    out = []
    for row in rows:
        cells = [_cell(v) for v in row][:len(named)]
        cells += [''] * (len(named) - len(cells))
        if any(cells):
            out.append(dict(zip(named, cells)))
    if len(out) > MAX_ROWS:
        raise IntakeError('TOO_MANY_ROWS')
    if not out:
        raise IntakeError('NO_ROWS')
    return {'headings': named, 'rows': out}


def read_text(text, has_headings=True):
    """Text pasted from a sheet, or a CSV file's contents. Any separator."""
    text = str(text or '').lstrip('﻿')
    if not text.strip():
        raise IntakeError('NO_ROWS')
    stripped = text.strip()
    if stripped[:1] in '[{':
        try:
            return read_json(json.loads(stripped))
        except ValueError:
            pass   # Not JSON after all: a name that starts with a bracket.
    first = next((line for line in text.splitlines() if line.strip()), '')
    # A sheet pasted from Google Sheets or Excel is tab separated; a CSV from
    # elsewhere may use commas, semicolons (common where the comma is the
    # decimal mark) or bars. The one that splits the first line most wins.
    delimiter = max(['\t', ',', ';', '|'], key=first.count)
    if first.count(delimiter) == 0:
        delimiter = '\t'   # One column: any separator reads it the same.
    rows = [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    rows = [row for row in rows if any(str(c).strip() for c in row)]
    if not rows:
        raise IntakeError('NO_ROWS')
    if has_headings:
        return _headed(rows[0], rows[1:])
    width = max(len(r) for r in rows)
    return _headed([''] * width, rows)


def _flatten(value, prefix=''):
    """{'profile': {'name': 'A'}} -> {'profile.name': 'A'}; lists joined."""
    out = {}
    if isinstance(value, dict):
        for key, inner in value.items():
            out.update(_flatten(inner, '%s%s.' % (prefix, key)))
    elif isinstance(value, list):
        if all(not isinstance(v, (dict, list)) for v in value):
            out[prefix[:-1]] = ', '.join(_cell(v) for v in value)
        else:
            for index, inner in enumerate(value):
                out.update(_flatten(inner, '%s%d.' % (prefix, index)))
    else:
        out[prefix[:-1]] = value
    return out


def _find_list(document, path=''):
    """The list of records in a JSON document: at `path` (dots), or the first
    list of objects found, nearest the top."""
    if path:
        node = document
        for part in str(path).split('.'):
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdecimal() and int(part) < len(node):
                node = node[int(part)]
            else:
                raise IntakeError('LIST_NOT_FOUND', path)
        if isinstance(node, list):
            return node
        raise IntakeError('LIST_NOT_FOUND', path)
    queue = [document]
    while queue:
        node = queue.pop(0)
        if isinstance(node, list) and node and all(isinstance(v, dict) for v in node):
            return node
        if isinstance(node, dict):
            queue.extend(node.values())
        elif isinstance(node, list):
            queue.extend(v for v in node if isinstance(v, (dict, list)))
    raise IntakeError('LIST_NOT_FOUND')


def read_json(document, path=''):
    """JSON from a file or, later, an API answer. The records may sit anywhere."""
    records = _find_list(document, path)
    flat = [_flatten(r) if isinstance(r, dict) else {'value': r} for r in records]
    headings = []
    for record in flat:
        for key in record:
            if key not in headings:
                headings.append(key)
    return _headed(headings, [[record.get(h) for h in headings] for record in flat])


def read_file(upload, has_headings=True, path=''):
    """An uploaded file: Excel, JSON, or delimited text of any kind."""
    size = getattr(upload, 'size', 0) or 0
    if size > MAX_BYTES:
        raise IntakeError('FILE_TOO_BIG')
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise IntakeError('FILE_TOO_BIG')
    name = str(getattr(upload, 'name', '') or '').lower()
    # Excel is a zip; the name can lie, the first bytes do not.
    if raw[:2] == b'PK' or name.endswith(('.xlsx', '.xlsm')):
        return _read_xlsx(raw, has_headings)
    for encoding in ('utf-8-sig', 'cp1252'):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise IntakeError('NOT_READABLE')
    if name.endswith('.json') or text.strip()[:1] in '[{':
        try:
            return read_json(json.loads(text), path)
        except ValueError:
            if name.endswith('.json'):
                raise IntakeError('NOT_READABLE')
    return read_text(text, has_headings)


def _read_xlsx(raw, has_headings):
    try:
        from openpyxl import load_workbook
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:                                       # noqa: BLE001
        raise IntakeError('NOT_READABLE')
    try:
        sheet = book.worksheets[0]
        rows = []
        for row in sheet.iter_rows(values_only=True):
            if len(rows) > MAX_ROWS + 1:
                raise IntakeError('TOO_MANY_ROWS')
            if any(v not in (None, '') for v in row):
                rows.append(list(row))
    finally:
        book.close()
    if not rows:
        raise IntakeError('NO_ROWS')
    if has_headings:
        return _headed(rows[0], rows[1:])
    return _headed([''] * max(len(r) for r in rows), rows)


def guess(headings):
    """A first answer for each heading. The organiser corrects it."""
    out = {}
    taken = set()
    for heading in headings:
        folded = _fold(heading)
        choice = 'keep'
        for key, words in _GUESSES.items():
            if folded in words and key not in taken:
                choice = key
                break
        if choice != 'keep':
            taken.add(choice)
        out[heading] = choice
    return out


def clean_columns(columns, headings):
    """The organiser's mapping, checked: known headings, known fields, and no
    field claimed twice (two columns saying "email" is a mistake to name, not
    to resolve by guessing)."""
    if not isinstance(columns, dict):
        raise IntakeError('MAPPING_NOT_AN_OBJECT')
    out = {}
    used = {}
    for heading in headings:
        field = str(columns.get(heading) or 'keep')
        if field not in FIELD_KEYS:
            raise IntakeError('UNKNOWN_FIELD', field)
        if field not in ('keep', 'ignore'):
            if field in used:
                raise IntakeError('FIELD_TWICE', field)
            used[field] = heading
        out[heading] = field
    if not set(used) & {'gamer_tag', 'username', 'full_name', 'first_name', 'last_name', 'email'}:
        raise IntakeError('NO_NAME_COLUMN')
    return out


def _values(row, columns):
    """One row as {field: text} plus the kept columns as {heading: text}."""
    values, kept = {}, {}
    for heading, field in columns.items():
        text = _cell(row.get(heading))
        if field == 'ignore':
            continue
        if field == 'keep':
            if text:
                kept[heading] = text
            continue
        values[field] = text
    if not values.get('full_name'):
        joined = ' '.join(p for p in (values.get('first_name'), values.get('last_name')) if p)
        if joined:
            values['full_name'] = joined
    return values, kept


_EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def _who(values):
    """The account this row is, or None, and the key that finds duplicates."""
    from vent_auth import placeholders
    from vent_auth.models import Users

    username = values.get('username', '').lstrip('@')
    email = values.get('email', '').lower()
    if email and not _EMAIL.match(email):
        email = ''
    user = None
    if username:
        user = Users.objects.filter(username__iexact=username).first()
    if user is None and email and not placeholders.is_no_mail(email):
        user = Users.objects.filter(email__iexact=email).first()
    key = ((username and 'u:' + username.lower())
           or (email and 'e:' + email)
           or (values.get('gamer_tag') and 't:' + values['gamer_tag'].lower())
           or (values.get('full_name') and 'n:' + values['full_name'].lower()))
    return user, key, email


def apply(tournament, rows, columns, *, commit=False, actor=None, partner=None,
          outside_column=None):
    """Each row as an entrant, or the reason it is not one.

    Returns {rows: [...], counts: {...}, warnings: [...]}. With `commit` False
    nothing is written. Each row is its own transaction, so one bad row does
    not undo the forty good ones before it.

    With `partner` (the API's door) each entrant is also written in that
    partner's book (partner_entries.py), which adds: its own id per player
    (read from `outside_column`), teams in a team tournament, and putting back
    somebody it took out. A list using none of that answers as it always did.
    """
    from vent_auth import placeholders
    from .models import TournamentRegistration
    from .partner_entries import OUTSIDE_ID, Book, TeamFull

    headings = list(columns)
    columns = clean_columns(columns, headings)
    entrants = list(TournamentRegistration.objects.filter(tournament=tournament, user__isnull=False)
                    .values_list('user_id', 'user__username', 'intake_data'))
    already = {user_id for user_id, _name, _data in entrants}
    # Who is already in from an earlier import of a list like this one: by the
    # row key that import kept, and by username, so a player who came in with
    # only a gamer tag is recognised the second time instead of made twice.
    known = {}
    for user_id, username, data in entrants:
        known['t:' + (username or '').lower()] = (user_id, username)
        if isinstance(data, dict) and data.get('_key'):
            known[data['_key']] = (user_id, username)
    seen = set()
    reserved = set()   # handles promised to new players earlier in this list
    book = Book(tournament, partner, commit=commit, reserved=reserved) if partner else None
    if book:
        book.remember(already, known)
    gone_ours = book.gone() if book else set()
    out = []
    for index, row in enumerate(rows, start=1):
        values, kept = _values(row, columns)
        user, key, email = _who(values)
        name = (values.get('gamer_tag') or values.get('full_name')
                or values.get('username') or email)
        line = {'row': index, 'name': name, 'status': '', 'code': '', 'username': '', 'note': ''}
        out.append(line)
        oid, team, mine, back = '', None, None, False
        if book:
            oid = _cell(row.get(outside_column)) if outside_column else ''
            if oid:
                line['outside_id'] = oid[:64]
                if not OUTSIDE_ID.match(oid):
                    line.update(status='skipped', code='OUTSIDE_ID_INVALID')
                    continue
                mine = book.for_id(oid)
                # An id alone names somebody already here; a new player needs a name.
                key = 'o:' + oid if mine is not None or key else None
        if not key:
            line.update(status='skipped', code='NO_NAME')
            continue
        if key in seen:
            line.update(status='duplicate', code='DUPLICATE_IN_LIST')
            continue
        seen.add(key)
        if oid:
            key = _who(values)[1] or key   # the row key kept on the entry, as for any list
        if mine is not None:
            # The same id is the same player, whatever name came with it.
            user, line['ours'] = mine.user, True
            if not book.here(mine):
                if book.declined(mine) and not (book.turned_away(mine) and book.put_back(mine)):
                    line.update(status='skipped', code='ENTRY_DECLINED', username=user.username)
                    continue
                if book.put_back(mine):
                    line.update(status='already_in', code='ALREADY_IN', username=user.username, ours=False)
                    continue
                if book.closed:
                    # Not coming back, so their name is left alone too.
                    line.update(status='skipped', code=book.closed)
                    continue
            book.rename(line, mine, values)
            line['username'] = line['username'] or user.username
            if book.here(mine):
                line.update(status='already_in', code='ALREADY_IN')
                book.already_in_team(line, mine, values.get('team'))
                continue
            back = True
        elif values.get('username') and user is None:
            line.update(status='skipped', code='USERNAME_NOT_FOUND')
            continue
        elif (user is not None and user.user_id in already) or (user is None and key in known):
            found, username = ((user.user_id, user.username) if user is not None else known[key])
            verdict = book.verdict(found, oid) if book else 'theirs'
            if (verdict == 'another' and user is not None
                    and not book.here(book.by_user[found])):
                verdict = 'revive'   # The same account under a new id of theirs.
            if verdict == 'another' and user is None:
                pass   # Our own player of the same name under another id: a second person.
            elif (verdict == 'revive' and not book.declined(book.by_user[found])
                  and not book.put_back(book.by_user[found])):
                mine, back, user = book.by_user[found], True, book.by_user[found].user
            elif book and found in book.by_user and book.shut_out(book.by_user[found]):
                line.update(status='skipped', code='ENTRY_DECLINED', username=username)
                continue
            else:
                line.update(status='already_in', code='ALREADY_IN', username=username)
                if book:
                    if oid:
                        line['ours'] = verdict != 'theirs'
                    if found in book.by_user:
                        book.already_in_team(line, book.by_user[found], values.get('team'))
                continue
        if book and oid and book.closed:
            line.update(status='skipped', code=book.closed, username='')
            continue
        if book and book.size > 1 and values.get('team'):
            if not back and book.on_another_side(user):
                line.update(status='already_in', code='ALREADY_IN', username=user.username)
                continue
            team = book.team(values['team'])
        if mine is not None and mine.made_account and placeholders.is_placeholder(user):
            # Ours coming back: the same account, told as the new entry it is.
            line.update(status='new', code='NEW_PLACEHOLDER', username=line['username'] or user.username)
        elif user is not None:
            line.update(status='match', code='ACCOUNT_FOUND', username=line['username'] or user.username)
        else:
            wanted = values.get('gamer_tag') or values.get('full_name') or email.split('@')[0]
            handle = placeholders.handle_from(wanted)
            free = placeholders.free_handle(handle)
            n = 2
            while free.lower() in reserved:
                free = placeholders.free_handle('%s_%d' % (handle, n))
                n += 1
            reserved.add(free.lower())
            line.update(status='new', code='NEW_PLACEHOLDER', username=free)
            if free.lower() != handle.lower():
                line['note'] = 'NAME_TAKEN'

        seed = None
        if values.get('seed'):
            try:
                seed = max(1, int(float(values['seed'])))
            except ValueError:
                seed = None
        paid = _fold(values.get('paid')) in TRUE_WORDS if values.get('paid') else None
        data = dict(kept)
        data['_key'] = key
        for field in ('phone', 'team', 'photo'):
            if values.get(field):
                data[field] = values[field]

        if team is not None and not book.seat(line, team):
            continue
        if book:
            if oid:
                line['ours'] = True
            if team is None and book.size > 1:
                book.new_sides += 1

        if not commit:
            continue
        try:
            with transaction.atomic():
                made_account = user is None
                if user is None:
                    user = placeholders.make(line['username'], values.get('full_name', ''), email)
                    line['username'] = user.username
                if team is not None:
                    registration = book.join(team, user, actor, data, seed, paid)
                else:
                    registration, made = TournamentRegistration.objects.get_or_create(
                        tournament=tournament, user=user,
                        defaults={'status': 'confirmed', 'source': 'api' if book else 'import',
                                  'intake_data': data})
                    update = []
                    if not made and back and registration.status == 'withdrawn':
                        registration.status = 'confirmed'
                        update.append('status')
                    elif not made:
                        line.update(status='already_in', code='ALREADY_IN')
                        continue
                    if seed is not None:
                        registration.seed = seed
                        update.append('seed')
                    if paid is not None:
                        registration.entry_fee_paid = paid
                        update.append('entry_fee_paid')
                    if update:
                        registration.save(update_fields=update)
                if book:
                    book.record(user, registration, outside_id=oid,
                                sent_name=values.get('gamer_tag') or values.get('full_name') or '',
                                made_account=made_account)
                    gone_ours.discard(user.user_id)
                already.add(user.user_id)
                known[key] = (user.user_id, user.username)
                line['done'] = True
        except TeamFull:
            line.update(status='skipped', code='TEAM_FULL')
        except Exception:                                   # noqa: BLE001
            line.update(status='skipped', code='COULD_NOT_ADD')

    counts = {}
    for line in out:
        counts[line['status']] = counts.get(line['status'], 0) + 1
    warnings = []
    cap = tournament.max_number_of_teams or 0
    adding = counts.get('match', 0) + counts.get('new', 0)
    total = len(already - gone_ours) + (0 if commit else adding)
    if book and book.size > 1:
        total = book.sides_before + book.new_sides   # a team tournament's places are sides
    if cap and total > cap:
        warnings.append({'code': 'OVER_CAPACITY', 'cap': cap, 'total': total})
    result = {'rows': out, 'counts': counts, 'warnings': warnings, 'committed': bool(commit)}
    if book and book.teams:
        result['teams'] = book.teams_said()
    return result
