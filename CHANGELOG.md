# Changelog

Releases follow vMAJOR.MINOR.PATCH and count the website and the server as one product.

## Unreleased

### Added
- An event's tickets can be priced and charged in any currency the payment account takes, pounds included.
- `GET /event/<name>/access/` says what the reader may do on an event; a new helper is told and given the way in.

### Security
- The sign-in screen's email lookup answers only what comes next and is limited. The old one gave a username for any email address.

### Fixed
- An entry the organiser declined is told apart from one the player took back.
- `api.v-ent.co/favicon.ico` answers.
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
