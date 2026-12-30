# Changelog

Releases follow vMAJOR.MINOR.PATCH and count the website and the server as one product.

## Unreleased

## v1.12.0 - 2026-12-30

### Added
- Prices shown in other currencies follow the Central Bank of Nigeria's official dollar rate, read every 15 minutes (`manage.py read_cbn_rate`), plus a margin an admin sets on the Exchange rates page (`PATCH /auth/admin/rates/margin/`, starts at 0). Other currencies are worked out through that dollar. Display only: what a card is charged does not change.
- A CBN rate more than 20% away from the last one waits for a second day that agrees. Whoever keeps the rates is told once when a rate is held or two business days old.
- `/auth/currencies/` says whose dollar is in use and its day (`dollar`).

### Changed
- A rate typed by an admin stays until they press "Follow the CBN rate" (`PATCH /auth/admin/rates/<code>/ {"follow": true}`). It used to last until the next nightly read.

## v1.11.0 - 2026-12-30

### Added
- Partner API, registrations (`tournaments:registrations:write`): a partner can take out a player it added (`DELETE /api/v1/tournaments/<name>/registrations/<reference>/`, until the tournament starts or is drawn), send its own id for each player (`outside_id`, which also carries a change of name to the account made for them), and in a team tournament send team names, which become teams of the tournament. A row with an `outside_id` that would be a new entrant after the draw or the start is skipped with `BRACKET_DRAWN` or `TOURNAMENT_STARTED`, since the partner could not take it out again. A player the organiser took out of a team, or whose team the organiser deleted, stays out when the partner sends them again (`ENTRY_DECLINED`).

## v1.10.0 - 2026-12-25

### Added
- A match can be started: `POST /tournament/match/<id>/start/` for whoever records results, `/tournament/<name>/floor/<match>/start/` for a game house's people, and the same for its own system on the partner API. No score is written, twice is harmless, `/start/undo/` takes a wrong press back while there is no score, and `started_at` says when. Several matches play at once; a station plays one unless told otherwise (`STATION_BUSY`).
- The site has one Start match button, in Match Control, the match room, a station's desk and the floor.

### Changed
- A game house's system is told at once of a result taken back and of a moved tournament, not up to a minute later. Its read of a tournament carries `started_at` for each match.
- A match being played is called late from when it began, not from its slot.

## v1.9.0 - 2026-12-25

### Changed
- While USDT payouts are off no crypto address can be added (`USDT_NOT_OPEN`), and the site is told so (`usdt_payouts_enabled`).

### Added
- Organisations have the type "Game house". An organiser can say a tournament is played at one (`/tournament/<name>/houses/`), and its owner and the managers who run its tournaments can set which station a match is played on (`/tournament/<name>/floor/`), nothing else.
- Either side can end it, and it ends by itself when the organisation stops being a game house.
- Being played at a game house is now asked first: nothing is granted until the house accepts or declines (`/organization/<name>/hosting/<row>/accept/`), unless the organiser runs the house too.
- A game house keeps its branches and stations (`/organization/<name>/house/`), by hand or through its own system. An organiser picks from them for a tournament; a name or console change follows into tournaments that are not over, and a station marked not working or removed takes no new match.
- Partner API for a game house's own system, behind the new reviewed scope `houses:manage`: send the branches and stations, answer and read the tournaments played there (a private one too), set the station of a match, and be told by signed webhook of every change.

## v1.8.0 - 2026-12-25

### Changed
- V-ENT verifies nobody for now, people or organisations. One switch, `VERIFICATION_ENABLED` (off), read through `vent_auth.kyc`, decides at every door: paid and prize tournaments, claiming a name, withdrawals, approving a payout, entry rules, badges, and asking to be verified. The site gets it as `verification_enabled`.

### Fixed
- Entering a paid or prize tournament and withdrawing refused anybody not verified, and nobody could be.

## v1.7.0 - 2026-12-25

### Added
- An invite code can open and close at set times, take a set number of people, be changed, and be removed while unused; `GET /tournament/<name>/join/<code>/` says what a link opens.
- A player can claim the place an organiser typed under their name: asked for through a link, answered by the organiser or a helper who places entrants; the bracket, seed and results stay with the place.
- Partner API: `GET /api/v1/tournaments/<name>/stations/` and `POST .../matches/<match>/station/`, behind the new reviewed scope `tournaments:stations:write`, in tournaments the key's owner runs or was allowed to. The bracket answer carries each match's station.

### Fixed
- Two people could pass one single-use code at the same moment, and pressing Join again used up a second place on a code.
- Two station changes at the same moment could put two matches on one station.
- The sign-in page's question about Discord is answered without an error when Discord is not set up.

### Internal
- The event ticket and identity rules of an entry are each one function, asked by registering and by claiming.
- check-all writes its route list to one file instead of leaving a new one behind on every run.

## v1.6.0 - 2026-12-25

### Added
- An event's tickets can be priced and charged in any currency the payment account takes, pounds included.
- `GET /event/<name>/access/` says what the reader may do on an event; a new helper is told and given the way in.
- An organiser can allow an approved venue partner to show a private tournament or an unlisted event, and take it back; the partner API then answers for it to that partner only, with `show_on`.
- The people who hold an organisation's tournaments area can run its tournaments; money, prizes, helpers and cancelling stay the organiser's.
- Reviews: one model for events, tournaments, stalls, products, marketplace listings, series, memberships and Premium, written only by people who used the thing, with reporting and moderation. The old marketplace and anime ratings moved into it.
- `GET /reviews/waiting/` lists what a signed-in person can still review.
- Football half-time scores: reported, confirmed, disputed and corrected apart from the full-time score, and on the overlay feed, exports, venue file and partner bracket.

### Security
- Match reports, answers and disputes are limited to twenty a minute for each player.
- A wrong wallet PIN at a stall counts towards the lock, as at every other door.
- The sign-in screen's email lookup answers only what comes next and is limited. The old one gave a username for any email address.
- The partner API no longer answers for an unlisted event by its id unless its organiser has allowed that partner.

### Fixed
- Attaching a tournament to an organisation takes the tournaments area, and somebody who plays cannot rule their own side's dispute.
- An entry the organiser declined is told apart from one the player took back.
- `api.v-ent.co/favicon.ico` answers.
- Cancelling a tournament tells everybody who was in, with the reason and what came back; the organiser's cancel and an admin's are one rule, and neither can run twice.
- Cancelling an event refunds orders waiting to be collected at its stalls and the pitches people paid for, not only tickets.
- Nothing is sold at an event that has been called off, and a card payment that lands after the cancel is sent back.
- An entry made while a tournament is being cancelled is refused instead of charged.
- A payment page that comes back twice at once issues one set of tickets, and a card refund already with the gateway is not asked for again.
- Editing an event can no longer cancel or restore it without the refunds; each has its own door.
- A match nobody played (a walkover, a cancelled match) takes no score and no dispute.
- A dispute reaches everybody who can rule on it, not the organiser alone.
- A tournament's page data says when an event ticket is the only way in and what service fee a player pays on top.
- The admin tournaments list called the start date the created date.
- Somebody still waiting to be accepted is not on the stream, and putting them in a match accepts them.
- The overlay editor measures every picture in a design, so a soft one is said to be soft.

### Changed
- Each ready design says where its video windows are.

### Internal
- A check for date fields that store the event instead of the date.

## v1.5.0 - 2026-12-25

### Added
- Overlay library: 94 ready overlays, each tested against the same rules, with the list of every type and its default.
- Looks and the production kit: what was changed on an overlay is stored beside the file, never written into it.
- An overlay file can be replaced with its link kept, and the previous file put back.
- Stage plans, votes on the format and joint places are decided by the server and answered with codes.
- Battle royale totals, group numbers and the next match are in the overlay feed.

### Changed
- An overlay reloads itself when its file or the runtime changes.
- An overlay address typed with the site's host reaches the overlay.
- Two people saving the same overlay, wiring or stage plan no longer write over each other: the second is told.

### Fixed
- A tournament, event or team with history can be deleted on MySQL.
- A helper can open a draft they were given a role on.
- A design that is not a design is refused with a code instead of an error.
- An overlay in the Program link behaves as on air: held clear until its data arrives, no editor placeholders.
- A picture that is gone is hidden on air instead of drawing an empty box.
