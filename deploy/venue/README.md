# The venue copy: V-ENT on a venue PC (build list B15)

For a venue whose internet cannot be trusted. Layo, 3 December 2026 (inbox 608-2): a LAN fallback "can",
in the event's own design. The fallback is V-ENT itself, run on one PC at the venue, holding a copy of one
tournament. Phones and the OBS machine on the venue network reach it by the PC's address.

Nothing about this changes live. Results come back to live through the organiser's console, checked first,
and a result live already has differently is refused rather than overwritten.

## Before the day (with internet)

1. On the venue PC install Python 3.11, Node 22 with pnpm, and Git.
2. Clone both repositories next to each other:

       git clone https://github.com/Layott/V-ENT-BACKEND.git
       git clone https://github.com/Layott/V-ENT-FRONTEND.git

3. In V-ENT-BACKEND: `python -m venv venv`, then `venv\Scripts\pip install -r requirements.txt`.
4. In V-ENT-FRONTEND: `pnpm install`. (The site is built by the start script once the PC knows its
   address at the venue: the API address is baked into the build.)
5. On live, in the tournament's console (Actions, Venue copy), press **Copy down for the venue**. Do it as
   late as you can before play: the copy is the tournament as it stood at that moment. Put the file on the PC.

## Start it (at the venue)

From V-ENT-BACKEND, in PowerShell:

    .\deploy\venue\start-venue.ps1 -Copy C:\path\to\<slug>-venue-copy.json

The first run makes a fresh database (`venue.sqlite3`), loads the copy and starts both halves:
the API on port 8000 and the site on port 3005, both listening on the venue network. It prints the address
phones and the OBS PC use (http://<this PC>:3005). A later run without `-Copy` starts what is already there;
with `-Copy` and `-Replace` it loads a newer copy over it.

**Check the printed address before anyone uses it.** It is the address of the adapter with a default
gateway, which is the venue network on a normal laptop. A PC with WSL, Hyper-V or a VPN has more than one;
if the printed address is not the one the venue router gave this PC, run again with it named:
`.\deploy\venue\start-venue.ps1 -Ip 192.168.1.20`. The site is rebuilt for a new address, which takes a few
minutes once.

The script sets everything a fresh clone lacks (there is no .env on a venue PC): a key for the API and one
for sign-in, made once and kept in `venue-secrets.txt` beside `venue.sqlite3` (never the live ones); the
venue address for the site, CORS and sign-in. The first time, Windows asks whether Python and Node may use
the network: allow them on private networks, or phones and the OBS PC cannot reach the site.

`VENT_VENUE=1` is set by the script. Only a machine with it may load a copy, because loading replaces people
with their anonymous copies (names and pictures, no email, no password), which must never happen on live.

The copy carries no passwords. The organiser and each helper on the tournament's staff list (moderators
included) arrive in the copy by username; give each a password on the venue copy, and they sign in as
themselves:

    venv\Scripts\python manage.py changepassword <username>

## OBS

Take the browser source addresses from the venue site's console exactly as on live
(Production, Layers), with the venue PC's address in place of v-ent.co. The uploaded designs came in the
copy and are served by the venue PC.

## After the day

From V-ENT-BACKEND:

    venv\Scripts\python manage.py venue_results <slug> results.json

Then on live (with internet), in the console (Actions, Venue copy, Send the results back): choose
`results.json`, press **Check the results**, read each row, then **Apply**. Each result goes through the same
rules as a score typed on live, in playing order, so winners advance as they would have. A row live already
has differently, or whose players differ, is refused and named; sending the same file twice changes nothing.
