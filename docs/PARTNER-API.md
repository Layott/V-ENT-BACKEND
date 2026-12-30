# The V-ENT Partner API

Everything a partner needs to read V-ENT data, and to let their own users sign in
with a V-ENT account.

Two separate things live here, with two separate ways of authenticating, and it
is worth being clear about which is which before reading further:

| | What it is | Who it acts as | How it authenticates |
|---|---|---|---|
| **Data API** | Read tournaments, events, teams, players, brackets | Your application | An API key you hold |
| **Sign in with V-ENT** | Let a person sign in to your site with their V-ENT account | A person, with their permission | OAuth2 authorization code with PKCE |

A key never signs anybody in. A sign-in token never reads the data API. They are
different credentials for different jobs, and neither is a way to get the other.

- Base URL for the data API: `https://api.v-ent.co/api/v1`
- Base URL for sign-in: `https://api.v-ent.co/partners`
- Everything is HTTPS. There is no HTTP endpoint.

---

## Part one: the data API

### Getting a key

1. Apply at `https://v-ent.co/partners`. Tell us what you are building and tick
   the scopes you need.
2. An admin reviews it. You are told what was granted, which may be fewer scopes
   than you asked for.
3. Once approved, issue a key from your partner page.

**The secret is shown once.** It is stored as a hash, so nobody at V-ENT can
read it back to you, including us. Lost it means issue a new key and revoke the
old one. You may hold **five** live keys at a time, which is enough to rotate
without downtime; issue the new one, move your traffic, revoke the old one.

### Sending the key

```http
GET /api/v1/tournaments/ HTTP/1.1
Host: api.v-ent.co
Authorization: Bearer vent_pk_<key id>.<secret>
```

The whole string after `Bearer ` is the credential: prefix, key id, a dot, and
the secret. Send it exactly as it was given to you.

### The response envelope

Every response, success or failure, has the same four keys. Nothing else ever
appears at the top level.

```json
{
  "status": "success",
  "data": { },
  "message": "Tournaments"
}
```

```json
{
  "status": "error",
  "code": "SCOPE_REQUIRED",
  "message": "This key does not have the tournaments:read scope.",
  "data": null
}
```

**Branch on `code`, never on `message`.** The message is written for a human and
is subject to being reworded; the code is the contract.

### Pagination

Every list endpoint pages the same way.

| Parameter | Default | Maximum |
|---|---|---|
| `page` | 1 | no limit, but a page past the end is empty |
| `page_size` | 25 | 100 |

```json
{
  "status": "success",
  "data": {
    "results": [ ],
    "page": 1,
    "page_size": 25,
    "total": 137,
    "has_more": true
  },
  "message": "Tournaments"
}
```

Page with `has_more` rather than by comparing counts. It is computed from the
same query that produced the rows, so it cannot disagree with them.

### Scopes

Granular on purpose, because "give them API access" is not a decision anybody
should have to make in one lump.

| Scope | Opens |
|---|---|
| `events:read` | Events, their schedule and their venues |
| `events:tickets:read` | Ticket types and remaining capacity |
| `tournaments:read` | Tournaments, formats, prize pools, schedules |
| `tournaments:participants:read` | Who is registered for a tournament |
| `tournaments:brackets:read` | Brackets, matches and results |
| `teams:read` | Team profiles and rosters |
| `players:read` | Public player profiles |
| `players:stats:read` | Player win and loss records |
| `rankings:read` | Platform rankings |
| `tournaments:stations:write` | Set which station a match is played on, in tournaments you run or are allowed to |
| `tournaments:registrations:write` | Add registrations to tournaments the key's owner runs, and take out the ones this key added |

Both the **key** and the **partner** are checked on every request. A partner
suspended after a key was issued stops working immediately, not at the next
issue.

### Endpoints

`GET /api/v1/` needs no key at all. It returns the scope catalogue and the
endpoint list, so a new integration can discover the surface before it has a
credential.

| Method | Path | Scope | Notes |
|---|---|---|---|
| GET | `/api/v1/` | none | What this API offers |
| GET | `/api/v1/whoami/` | any valid key | Which partner this key belongs to, and its scopes |
| GET | `/api/v1/events/` | `events:read` | Filter with `?game=<title>` |
| GET | `/api/v1/events/<id>/` | `events:read` | |
| GET | `/api/v1/tournaments/` | `tournaments:read` | |
| GET | `/api/v1/tournaments/<id>/` | `tournaments:read` | |
| GET | `/api/v1/tournaments/<id>/participants/` | `tournaments:participants:read` | |
| GET | `/api/v1/tournaments/<id>/bracket/` | `tournaments:brackets:read` | Rounds and matches |
| GET | `/api/v1/teams/` | `teams:read` | |
| GET | `/api/v1/teams/<id>/` | `teams:read` | |
| GET | `/api/v1/players/<username>/` | `players:read` | By username, not by id |
| GET | `/api/v1/rankings/` | `rankings:read` | |
| GET | `/api/v1/tournaments/<slug or id>/stations/` | `tournaments:brackets:read` | Stations and open matches |
| POST | `/api/v1/tournaments/<slug or id>/matches/<match_id>/station/` | `tournaments:stations:write` | Set a match's station |
| POST | `/api/v1/tournaments/<slug or id>/registrations/` | `tournaments:registrations:write` | Send players in |
| DELETE | `/api/v1/tournaments/<slug or id>/registrations/<reference>/` | `tournaments:registrations:write` | Take one out again |

Only published, public records are returned. Drafts and anything belonging to a
suspended account are not in these results, and no scope opens them. Private
tournaments and unlisted events are not returned either, unless their organiser
has allowed you to show them.

The reads of a tournament also include `/api/v1/tournaments/<id>/stats/`
(`tournaments:brackets:read`), and `/structure/` and `/standings/` under a slug
or id (`tournaments:structure:read`).

### Private tournaments and events at your venue

An organiser can allow your venue to show one private tournament or unlisted
event. They pick you by your public name on their own console; there is nothing
for you to call. You need to be approved and to hold `tournaments:read` (for a
tournament) or `events:read` (for an event).

While the permission is live:

- the reads above answer for that record to your keys, each with its own scope,
  and it appears in your own `tournaments/` or `events/` list;
- every such answer carries `show_on`, in `data` for a single read and on the
  row in a list;
- the fields are the ones a public record gives, and nothing more;
- the answer is sent with `Cache-Control: no-store`.

| `show_on` | Where you may show it |
|---|---|
| `screens` | The screens at your venue only |
| `site` | Those screens and your website |

A public record never carries `show_on`. A draft tournament is not returned even
with a permission; it appears once it is published.

Making the record public (or listing the event) also ends the permission; it
does not come back if the record is made private again.

The organiser can take the permission back at any time. Your very next read of
that record answers `404` with the same body as a record that does not exist,
so stop showing it then, and do not keep a copy to show later.

### Setting which station a match is played on

`tournaments:stations:write` is reviewed. It writes one thing, a match's
station. It works in a tournament the key's owner organises, runs through its
organisation or records results for as a helper, or one whose organiser allowed
you under "Venues that may set stations". The organiser can take that back at any
time, and your next write answers `403`. A private tournament answers `404`
unless its organiser has also allowed you to show it.

```bash
curl https://api.v-ent.co/api/v1/tournaments/lagos-cup/stations/ \
  -H "Authorization: Bearer vent_pk_<key id>.<secret>"

curl -X POST https://api.v-ent.co/api/v1/tournaments/lagos-cup/matches/4821/station/ \
  -H "Authorization: Bearer vent_pk_<key id>.<secret>" \
  -H "Content-Type: application/json" \
  -d '{"station": "station-2"}'
```

In the list, `participant_1` and `participant_2` are the username or team name, as
in the bracket; `participant_1_name` and `participant_2_name` are the names to show.

`station` is the name or slug of a station the organiser set up; `""` clears it.
A tournament with no stations takes only `""`. A station that already
holds another open match at that time, or a player due elsewhere, answers `409
MATCH_CLASH` with `data.clashes`; send `"allow_clash": true` to keep it. A clash
with a tournament you cannot read says when and where, and nothing else.

| Code | HTTP | What happened |
|---|---|---|
| `STATION_REQUIRED` | 400 | No `station` in the body, or it is `null` |
| `UNKNOWN_STATION` | 400 | Not one of this tournament's stations |
| `STATIONS_NOT_ALLOWED` | 403 | You may not set stations in this tournament |
| `MATCH_NOT_FOUND` | 404 | No such match in this tournament |
| `MATCH_NOT_OPEN` | 409 | The match is finished |
| `MATCH_CLASH` | 409 | Two matches at once; `data.clashes` |

### Sending registrations in

`tournaments:registrations:write` is reviewed, and the key's owner must be able to
place entrants in the tournament. Send your own list as it is: the players
anywhere in the body (`path` says where when there are several lists), any
headings. `columns` says which heading is which field (`gamer_tag`, `username`,
`full_name`, `first_name`, `last_name`, `email`, `phone`, `photo`, `team`,
`seed`, `paid`, `outside_id`, `keep`, `ignore`), or `mapping` names a mapping
saved on the import screen. `preview: true` answers what each row would become
and writes nothing. Somebody already in is never added twice.

```bash
curl -X POST https://api.v-ent.co/api/v1/tournaments/lagos-cup/registrations/ \
  -H "Authorization: Bearer vent_pk_<key id>.<secret>" \
  -H "Content-Type: application/json" \
  -d '{"records": [{"tag": "KojoFC", "team": "Lions", "outside_id": "m-41"}],
       "columns": {"tag": "gamer_tag", "team": "team"}}'
```

```json
{"status": "success", "message": "Registrations received.",
 "data": {"rows": [{"row": 1, "name": "KojoFC", "status": "new", "code": "NEW_PLACEHOLDER",
                    "username": "KojoFC", "note": "", "outside_id": "m-41", "ours": true,
                    "team": "Lions", "done": true}],
          "counts": {"new": 1}, "warnings": [], "committed": true,
          "teams": [{"name": "Lions", "status": "new", "code": "", "players": 1, "size": 2}]}}
```

Each row answers `new`, `match` (an existing V-ENT account), `already_in`,
`duplicate` or `skipped`, with a `code`.

**`outside_id`** is your own id for that player: 1 to 64 of letters, digits,
`. _ : -`. It needs no entry in `columns` when the heading is exactly
`outside_id`. Keep it the same for the same person for good. Sent again it
answers `already_in` with `ours: true`; with a new name it renames the account
V-ENT made for your player (`renamed: true`, the new `username`). An account
that belongs to a person is never renamed (`note: NAME_NOT_CHANGED`). Two ids
with one name are two players. Ids are compared exactly, capitals
included. A new name already taken on V-ENT gets a number (`note: NAME_TAKEN`). `ours: false` means the name is already entered
by somebody you did not send.

**Teams.** In a tournament with a team size above one, rows naming the same
`team` become one team, up to that size; later calls add to it. `data.teams`
answers for each. A name already used by a team you did not send is never
joined (`TEAM_NOT_YOURS`). Nobody is moved between teams: that answers
`TEAM_NOT_CHANGED`, and you take them out and send them again. Team names are
compared without case or accents.

Row codes added by these: `OUTSIDE_ID_INVALID`, `TEAM_FULL`, `TEAM_NOT_YOURS`,
`TEAM_NAME_TOO_LONG`, `TEAM_DECLINED`, `ENTRY_DECLINED`, `BRACKET_DRAWN`,
`TOURNAMENT_STARTED`.

Once the bracket is drawn or the tournament has started, a record with an
`outside_id` that would be a new entrant is skipped with `BRACKET_DRAWN` or
`TOURNAMENT_STARTED`: you could not take it out again. The organiser can still
add people.

### Taking a registration out

```bash
curl -X DELETE https://api.v-ent.co/api/v1/tournaments/lagos-cup/registrations/m-41/ \
  -H "Authorization: Bearer vent_pk_<key id>.<secret>"
```

```json
{"status": "success", "message": "Taken out.",
 "data": {"reference": "m-41", "outside_id": "m-41", "username": "KojoFC",
          "team": "Lions", "already_gone": false}}
```

`<reference>` is your `outside_id` (preferred) or the `username` we answered.
Only a player this partner added can be taken out, never somebody who signed up
on V-ENT. The entry is withdrawn and its place is free; a team is withdrawn when
its last player is. Sending the same player again puts them back, unless the
organiser declined them, took them out of their team or deleted the team
(`ENTRY_DECLINED`). Somebody with their own V-ENT account may sign up
themselves afterwards: that entry is theirs, and sending them again answers
`already_in` with `ours: false`. Asking twice answers success with `already_gone: true`.

| Code | HTTP | What happened |
|---|---|---|
| `ENTRY_NOT_FOUND` | 404 | You added nobody by that reference here |
| `BRACKET_DRAWN` | 409 | The bracket is drawn; ask the organiser |
| `TOURNAMENT_STARTED` | 409 | The tournament has started |
| `FORBIDDEN` | 403 | The key's owner does not run that tournament |

### A game house's own system

For software that runs gaming venues. `houses:manage` is reviewed. It lets your
system keep the branches and stations of the game houses that connect it, answer
and read the tournaments played there, and set their stations. V-ENT never takes
customers, prices or takings: fields it does not know are ignored and not stored.

**Getting connected.** Apply to the partner programme, ask for `houses:manage`,
and once approved take a live key. A game house's owner or admin then picks your
system on their organisation's page. One house has one system; you may serve many.
`GET /api/v1/houses/` lists the houses connected to you.

**Sending the structure.** Every send is the whole list; what you leave out is
marked removed. Your `id` is how a branch or station is recognised next time, so
keep it stable: a station `id` is used once in the whole house, and sending it in
another branch moves that station. A station typed in on V-ENT with the same name
in the same branch is taken over. It is all or nothing, at most 50 branches and
300 stations.

```bash
curl -X PUT https://api.v-ent.co/api/v1/houses/gamers-den/structure/ \
  -H "Authorization: Bearer vent_pk_<key id>.<secret>" \
  -H "Content-Type: application/json" \
  -d '{"branches": [{"id": "1", "name": "Ikeja", "location": "Lagos", "stations": [
        {"id": "st-7", "name": "PS5 1", "kind": "console", "consoles": 1,
         "players": 2, "working": true}]}]}'
```

`kind` is `console`, `pc`, `vr`, `table` or `other`; `consoles` 1 or 2; `players`
1 to 64. `GET` on the same address answers what V-ENT holds, with its own `ref`s.
While you are connected the house cannot edit the list on V-ENT. Send again
whenever something changes, including a station going out of order.

**Answering a request.** An organiser asks the house to host. You get
`tournament_asked`; `GET houses/<house>/tournaments/` lists asked and accepted
ones. While asked you see the title, game, dates, organiser and number of
entrants. `POST .../tournaments/<slug>/accept/` or `/decline/` answers (the house
may also answer on V-ENT, and `decline` also ends an accepted one).

**The one read.** `GET houses/<house>/tournaments/<slug>/` answers, for an
accepted tournament, private or not. This address and the two below it are the
only ones hosting opens: a private tournament stays `404` on the other partner
addresses (details, participants, stats, bracket, stations).

| Key | What |
|---|---|
| `tournament` | slug, title, game, start_date, end_date, status, organiser, entrants |
| `show_on` | `screens`: your venue's screens only. `site`: your website too. A private tournament is never `site` unless its organiser allowed it |
| `stages` | label, order, format, status, groups |
| `matches` | match_id, stage (its order), group, round, label, participant_1, participant_1_name, participant_2, participant_2_name, score_1, score_2, winner, status, scheduled_at, started_at, station |
| `standings` | a ranked table for each stage |
| `stations` | slug, name, consoles, streamed, working, from_house, house_station_id (your id) |

**Setting a station.** `POST .../tournaments/<slug>/matches/<match_id>/station/`
with `{"station": "st-7"}`: your id, or the station's name or slug; `""` clears
it. One of your own ids that is not set up in this tournament answers
`UNKNOWN_STATION`; it is never read as somebody else's name. `"allow_clash": true` keeps a clash. The refusals are those of the station
write above, plus `STATION_NOT_WORKING`.

**Starting a match.** `POST .../tournaments/<slug>/matches/<match_id>/start/`
says it is being played: `status` becomes `in_progress` and `started_at` is set.
No score is written, and a second press changes nothing. `.../start/undo/` takes a
wrong press back while there is no score. Several matches are `in_progress` at
once, each on its own station: read every row, never the first. A match started
on V-ENT looks the same and you hear of it as `tournament_changed`.

- `started_at` stays with a result. When the result is taken back, `status` is
  `scheduled` and `started_at` is null again, so a later start has a later time.
- A first live score starts a match too. A result can be recorded for a match
  nobody started: it goes from `scheduled` to `completed`, `started_at` null.
- `STATION_BUSY` carries `data.playing` (`match_id`, `label`, `station`), the match
  still being played there. `{"allow_clash": true}` starts this one as well. Moving
  a match that is being played onto that station answers `MATCH_CLASH` the same
  way. Both look inside one tournament: when you host two at once, keeping them
  off the same station is yours to do.
- A tie of several games starts as one match; its games are not started one by one.

Finished is `completed`, `walkover_p1`, `walkover_p2`, `bye` or `cancelled`.
`pending_opponent_confirm` and `disputed` mean play is over and the result is not
settled yet.

**When the tournament is on.** `tournament.start_date` and `tournament.end_date`
are in the list, in the read, and in the answer to `accept`. When the organiser
of one you accepted moves either, you hear `tournament_changed`: read it again and move what you
booked. `tournament_ended` means you are not hosting it any more.

**Webhooks.** `PUT houses/webhook/` with `{"url": "https://..."}` (https, public).
The signing secret is in the answer once; `{"rotate": true}` makes a new one and
the old one signs for another day. `GET` reads the address, `DELETE` removes it,
`POST houses/webhook/ping/` sends a test. Deliveries are retried for about two
days; answer any 2xx.

```json
{"id": "dl_5c0e1f9a2b7d4e11", "type": "event", "event": "tournament_changed",
 "created_at": "2026-12-25T10:00:00+00:00", "house": "gamers-den",
 "environment": "live", "data": {"slug": "lagos-cup", "title": "Lagos Cup"}}
```

The events are exactly:

| Event | Meaning |
|---|---|
| `tournament_asked` | An organiser asks the house to host |
| `tournament_accepted` | The house is hosting it |
| `tournament_ended` | It is not any more; `data.reason` is `taken_back`, `declined`, `left` or `not_a_game_house` |
| `tournament_changed` | Something you can read changed: read the tournament again |
| `house_connected`, `house_disconnected` | The connection began or ended |
| `ping` | The test you asked for (`house` is null) |

Every request is signed. `V-Ent-Signature` is `v1=` and the base64 HMAC SHA-256
of `POST`, a newline, the path (with any query), a newline, then
`V-Ent-Timestamp;host;V-Ent-Content-SHA256`, the last being the base64 SHA-256 of
the raw body. During a rotation there are two signatures, comma separated. Refuse
a timestamp more than five minutes off.

```python
import base64, hashlib, hmac, time

def is_from_vent(secret, path, host, headers, body):
    stamp = headers["V-Ent-Timestamp"]
    if abs(time.time() - int(stamp)) > 300:
        return False
    content = base64.b64encode(hashlib.sha256(body).digest()).decode()
    message = "POST\n%s\n%s;%s;%s" % (path, stamp, host.lower(), content)
    mac = hmac.new(secret.encode(), message.encode(), hashlib.sha256).digest()
    wanted = "v1=" + base64.b64encode(mac).decode()
    return any(hmac.compare_digest(wanted, given.strip())
               for given in headers["V-Ent-Signature"].split(","))
```

| Code | HTTP | What happened |
|---|---|---|
| `HOUSE_NOT_CONNECTED` | 404 | No such house connected to you |
| `TOURNAMENT_NOT_FOUND` | 404 | Not a tournament of that house |
| `HOUSE_NOT_ACCEPTED` | 409 | The house has only been asked |
| `BAD_STRUCTURE` | 400 | The list; `data.problems` is `[{path, problem}]` |
| `TOO_MANY_BRANCHES`, `TOO_MANY_HOUSE_STATIONS` | 400 | Over the limits |
| `STATION_NOT_WORKING` | 409 | That station is broken or removed |
| `STATION_BUSY` | 409 | Another match is being played on that station; `data.playing` |
| `SIDES_NOT_KNOWN` | 409 | A side of the match is not known yet |
| `MATCH_NOT_OPEN` | 409 | The match is finished, or its result is being settled |
| `MATCH_NOT_STARTED`, `MATCH_HAS_SCORE` | 409 | There is no start to take back |
| `TOURNAMENT_CANCELLED`, `TOURNAMENT_FINISHED` | 409 | Nothing in it can be set or started |
| `STUDIO_NO_ADDRESS` | 400 | No webhook address set |
| `URL_NOT_HTTPS`, `URL_HAS_CREDENTIALS`, `URL_PRIVATE_HOST`, `URL_TOO_LONG` | 400 | The address |

### Showing that the data came from V-ENT

`GET /api/v1/` carries a `brand` block, so you do not have to go and take a logo
off the website at whatever size you find it:

```json
"brand": {
  "name": "V-ENT",
  "legal_name": "Vermillion Encore",
  "url": "https://v-ent.co",
  "logo": "https://v-ent.co/images/logo_mark_red.png",
  "logo_svg": "https://v-ent.co/images/logo_mark_red.svg",
  "colour": "#ED1C24",
  "attribution": "Data from V-ENT",
  "attribution_url": "https://v-ent.co"
}
```

Use the mark to say where the data came from, at its own proportions and no
smaller than 24px tall. Do not recolour it, stretch it, or use it in a way that
suggests V-ENT endorses your product. Prefer the SVG; it stays sharp at every
size, which the PNG will not.

No key is needed to read this, because somebody deciding whether to integrate
has not got one yet.

### Rate limit

**60 requests a minute per key** by default. Ask if you need more and say what
for.

Over the limit answers `429` with code `RATE_LIMITED`. The counter is per key,
so splitting work across two keys doubles your budget legitimately, and rotating
a key does not reset a limit you are already over.

### Every error code

| Code | HTTP | What happened |
|---|---|---|
| `MISSING_KEY` | 401 | No `Authorization: Bearer` header |
| `MALFORMED_KEY` | 401 | Not a V-ENT key; check the `vent_pk_` prefix and the dot |
| `INVALID_KEY` | 401 | Unknown key id, or the secret is wrong. The same answer for both, so the endpoint cannot be used to discover which key ids exist |
| `PARTNER_INACTIVE` | 401 | The partner account is suspended or not approved |
| `SCOPE_REQUIRED` | 403 | Valid key, but this scope was not granted |
| `RATE_LIMITED` | 429 | Over 60 a minute |
| `EVENT_NOT_FOUND` | 404 | No such event, or it is not public |
| `TOURNAMENT_NOT_FOUND` | 404 | No such tournament, or it is not public |
| `TEAM_NOT_FOUND` | 404 | No such team |
| `PLAYER_NOT_FOUND` | 404 | No such player |

A `404` on a record that exists but is private is deliberate and is not a bug.
Telling you that a private tournament exists is itself a disclosure.

### A worked call

```bash
curl -s https://api.v-ent.co/api/v1/tournaments/?page_size=2 \
  -H "Authorization: Bearer vent_pk_abc123.s3cr3t"
```

```json
{
  "status": "success",
  "data": {
    "results": [
      {
        "id": 25,
        "slug": "naija-free-fire-weekly-12",
        "title": "Naija Free Fire Weekly #12",
        "game": "Free Fire",
        "format": "Single Elimination",
        "prize_pool": "220000.00",
        "entry_fee": "0.00",
        "starts_at": "2026-08-31T18:00:00Z",
        "url": "https://v-ent.co/tournaments/naija-free-fire-weekly-12"
      }
    ],
    "page": 1,
    "page_size": 2,
    "total": 37,
    "has_more": true
  },
  "message": "Tournaments"
}
```

### Things worth knowing before you build

- **Address records by `slug`, not by `id`.** Every V-ENT URL a person sees uses
  the slug, a renamed record keeps its old addresses working, and the slug is
  what you want in a link back to us.
- **Money is a decimal string, not a float.** `"220000.00"`. Parse it as a
  decimal. A prize pool that has been through a float is a prize pool you will
  eventually display wrong.
- **Times are UTC, ISO 8601, with the `Z`.** Convert for your own readers; do
  not assume Lagos.
- **Cache politely.** Rankings and finished brackets change rarely. A minute of
  caching costs you nothing and keeps you well inside the rate limit.

---

## Part two: sign in with V-ENT

OAuth2 authorization code with PKCE. If you have integrated "Sign in with
Google", this is the same shape and you can reuse that code path.

You never see a password. The code you receive dies in **ten minutes** and can
be spent **once**. The access token you get for it lasts **one hour** and reads
a small profile and nothing else.

### What you get, and what you do not

| Scope | What it reads |
|---|---|
| `identity` | Username, display name, country, avatar |
| `identity:email` | Email address |
| `identity:teams` | The teams this person belongs to |

`identity` is the default and is granted if you ask for nothing. There is **no
scope that reads a wallet, a balance, a transaction, a payout or a KYC
document**, and there will not be one. Do not ask; the answer is written into
the code rather than into a policy.

### Getting set up

SSO is reviewed separately from the data API, and asks for more, because signing
people in means handling their identity:

- registered legal name
- company or registration number
- a privacy policy URL that resolves
- a data protection contact
- your redirect addresses, one per line

Redirect addresses must be `https`, except `localhost` while you are building.
**An address that is not registered is refused**, which is what stops somebody
pointing your client id at their own server and collecting your users.

On approval you receive a `client_id` and a `client_secret`. **The secret is
shown once.**

### The flow

Everything is discoverable from one document, so you should not need to hardcode
any of these addresses:

```
GET https://api.v-ent.co/partners/sso/metadata/
```

```json
{
  "issuer": "https://api.v-ent.co",
  "authorization_endpoint": "https://v-ent.co/partners/authorize",
  "token_endpoint": "https://api.v-ent.co/partners/sso/token/",
  "userinfo_endpoint": "https://api.v-ent.co/partners/sso/userinfo/",
  "response_types_supported": ["code"],
  "grant_types_supported": ["authorization_code"],
  "code_challenge_methods_supported": ["S256"],
  "scopes_supported": ["identity", "identity:email", "identity:teams"],
  "token_endpoint_auth_methods_supported": ["client_secret_post"]
}
```

#### Step 1: make a PKCE pair

```js
const verifier = base64url(crypto.randomBytes(32));          // keep this
const challenge = base64url(sha256(verifier));               // send this
```

Keep the verifier in the user's session. It never leaves your server.

#### Step 2: send them to V-ENT

```
https://v-ent.co/partners/authorize
  ?client_id=vent_sso_5546807a1d3543f6cf6f5026
  &redirect_uri=https://your-site.com/auth/v-ent/callback
  &scope=identity identity:email
  &state=<random, and check it on the way back>
  &code_challenge=<the challenge>
  &code_challenge_method=S256
```

They see who is asking and what for, in their own language, and approve or
refuse. That screen is drawn from `sso_authorize_info`, so it always shows your
real name, website and privacy policy rather than a client id.

#### Step 3: they come back with a code

```
https://your-site.com/auth/v-ent/callback?code=<code>&state=<yours>
```

Check `state` matches what you sent. If it does not, stop: that request did not
start with you.

#### Step 4: trade the code for a token

```bash
curl -s -X POST https://api.v-ent.co/partners/sso/token/ \
  -H "Content-Type: application/json" \
  -d '{
    "code": "<the code>",
    "client_id": "vent_sso_5546807a1d3543f6cf6f5026",
    "redirect_uri": "https://your-site.com/auth/v-ent/callback",
    "code_verifier": "<the verifier you kept>"
  }'
```

```json
{
  "status": "success",
  "data": {
    "access_token": "…",
    "token_type": "Bearer",
    "expires_in": 3600,
    "scope": "identity identity:email"
  },
  "message": "Token issued."
}
```

Send **either** the `code_verifier` (PKCE, and what you should use) **or** the
`client_secret`. If a challenge was sent in step 2, the verifier is what is
checked and the secret is not consulted. Never put a client secret in anything
that runs in a browser.

`redirect_uri` must be identical to the one the code was issued for, character
for character.

#### Step 5: read the profile

```bash
curl -s https://api.v-ent.co/partners/sso/userinfo/ \
  -H "Authorization: Bearer <access token>"
```

```json
{
  "status": "success",
  "data": {
    "sub": "3f9a...",
    "username": "temiplays",
    "display_name": "Temi",
    "country": "NG",
    "avatar": "https://api.v-ent.co/media/profile_pictures/…",
    "email": "temi@example.com"
  },
  "message": "Profile"
}
```

`email` appears only with `identity:email`. `teams` only with `identity:teams`.

**Key the account on `sub`, not on `username`.** A person can change their
username; `sub` is stable for the life of the account, and it is the only field
here that is safe as a primary key on your side.

### SSO error codes

| Code | HTTP | What happened |
|---|---|---|
| `UNKNOWN_CLIENT` | 401 | No such `client_id`, or SSO is not enabled for it |
| `BAD_REDIRECT` | 400 | The redirect address is not registered, or does not match the one the code was issued for |
| `BAD_CODE` | 400 | The code is expired, already spent, or was not issued to this client |
| `BAD_VERIFIER` | 401 | The PKCE verifier does not hash to the challenge |
| `BAD_SECRET` | 401 | Wrong client secret, on a flow with no PKCE challenge |
| `BAD_CHALLENGE_METHOD` | 400 | Only `S256` is accepted. `plain` is not |
| `MISSING_TOKEN` | 401 | No bearer token on `userinfo` |
| `BAD_TOKEN` | 401 | The access token is unknown or has expired |
| `MISSING_REDIRECT` | 400 | No `redirect_uri` was sent |
| `NO_SCOPES` | 400 | No valid scope was requested |
| `NOT_APPROVED` | 403 | SSO has not been approved for this partner yet |

### What a person can do about you

Anybody who has signed in to your site with V-ENT can see the connection on
their V-ENT account and remove it. When they do, existing access tokens stop
working. Handle a `BAD_TOKEN` by sending them through the flow again rather than
by holding a dead session.

---

## Part three: signing in to V-ENT with your account

The mirror of part two: a V-ENT visitor signs in using **your** platform's
account. Written against plain OAuth2 and configured entirely by environment
variables, so it works the day you hand over a client id and secret, with no
code change on our side.

Until a provider is configured, `GET /partners/inbound/providers/` answers with
`configured: false` and the button does not appear anywhere on V-ENT. It fails
closed, not open.

To be listed, send us:

- your authorization and token endpoints
- a userinfo endpoint, and which field is the stable account id
- a client id and secret for V-ENT
- the scopes we should request

We will register `https://api.v-ent.co/partners/inbound/<your slug>/callback/`
as our redirect address.

---

## Part four: confirming your own usernames

An organiser running a tournament on V-ENT can require that every entrant holds
a real account on **your** platform - a Free Fire UID, a launcher name, a member
number. Without this they collect the usernames and read them one at a time.
With it, an entrant types their username and is admitted or turned away in under
a second, and nobody at either end reads anything.

This is the smallest integration in this document. One endpoint on your side.

### What we send

```http
POST https://your-platform.example/verify/
Authorization: Bearer <the secret you gave us>
Content-Type: application/json
User-Agent: V-ENT/1.0 (+https://v-ent.co)

{
  "field": "Free Fire UID",
  "value": "1234567890",
  "asked_at": "2026-08-28T21:14:03.221Z"
}
```

`field` is the label the organiser chose, so you can tell which of your
identifiers is being asked about if you accept more than one. `value` is exactly
what the entrant typed, untrimmed and unvalidated - it is your identifier, so
you are the one who knows what a valid one looks like.

**That is the whole payload.** We do not send the entrant's name, their email,
their V-ENT account id, or which tournament they are entering. A partner
confirming a username does not need to know who is asking about whom, and a
smaller payload is a smaller thing to be asked about under a data request.

### What to answer

```json
{ "verified": true }
```

```json
{ "verified": false, "message": "No account with that UID." }
```

`verified` is required and must be a real boolean. `message` is optional, at
most 300 characters, and is **shown to the entrant as you wrote it** - so write
it for them, not for a log. "No account with that UID" tells somebody what to
do; "ERR_LOOKUP_FAILED" does not.

Answer within **4 seconds**. We give up after that.

### What happens when you cannot answer

Every one of these leaves the entrant's submission waiting for the organiser to
read, exactly as if you were not connected at all:

| What we see | What we do |
|---|---|
| Timeout, connection refused, DNS failure | Falls back to the organiser |
| `5xx` | Falls back to the organiser |
| `401` or `403` | Falls back, and we log that our credential was refused |
| `4xx` | Falls back to the organiser |
| A body that is not JSON | Falls back to the organiser |
| A `200` with no `verified` key | Falls back to the organiser |

That last row is deliberate and worth understanding. A login page or a
maintenance page served with a `200` is the most common way an integration goes
wrong, and it must never read as approval. **We never treat an unrecognised
answer as a yes.**

The consequence for you: an outage on your side does not block anybody's
registration. It quietly turns the automatic check back into the manual one.

### What we never do

- We never retry. One request per submission. An entrant who sends the same
  username again produces one more request, and that is the only way to get one.
- We never call you when the page is merely being viewed. The request happens
  once, when the entrant presses Send.
- We never cache a `false`. Somebody who fixes their account and sends again
  gets a fresh answer.

### To turn it on

Send us:

- the URL to POST to (https only)
- a secret for us to send in `Authorization`, which you can rotate whenever you
  like by sending us a new one

Then organisers can add "a partner confirms the account" to a tournament and
name you. Until you send those two things, the requirement still works - it is
simply read by the organiser instead, which is what it does today.

---

## Support and change policy

- The API is versioned in the path. `v1` will not have fields removed or
  renamed under it. New fields may be added, so parse permissively and ignore
  what you do not recognise.
- Breaking changes arrive as `v2`, and `v1` keeps running.
- Something wrong or missing here: say so. This document is checked into the
  backend repository as `docs/PARTNER-API.md` and is meant to be corrected.
