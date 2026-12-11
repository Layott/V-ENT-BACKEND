#!/usr/bin/env bash
# Sets the Google sign-in app (OAuth client) V-ENT uses, in the backend and the
# website, without the secret passing through anybody else: it is typed here,
# hidden, by the owner. Backs both files up, restarts, and checks (inbox 669).
set -euo pipefail
read -rp "Google Client ID: " GID
read -rsp "Google Client secret (hidden as you type): " GSEC; echo
case "$GID" in *.apps.googleusercontent.com) ;; *) echo "That is not a Client ID (it ends in .apps.googleusercontent.com). Nothing changed."; exit 1;; esac
[ -n "$GSEC" ] || { echo "No secret given. Nothing changed."; exit 1; }
stamp=$(date +%Y%m%d-%H%M%S)
for f in /srv/vent/backend/.env /srv/vent/frontend/.env.production; do
  cp "$f" "$f.bak-$stamp"
  GID="$GID" GSEC="$GSEC" python3 - "$f" <<"PY"
import os, sys
p = sys.argv[1]
want = {"GOOGLE_CLIENT_ID": os.environ["GID"], "GOOGLE_CLIENT_SECRET": os.environ["GSEC"]}
out, seen = [], set()
for line in open(p).read().splitlines():
    key = line.split("=", 1)[0]
    if key in want:
        out.append(key + "=" + want[key]); seen.add(key)
    else:
        out.append(line)
out += [k + "=" + v for k, v in want.items() if k not in seen]
open(p, "w").write("\n".join(out) + "\n")
PY
done
echo "Saved. Restarting..."
sudo systemctl restart vent-api
for port in 3000 3001; do
  sudo systemctl restart "vent-web@$port"
  for i in $(seq 1 45); do curl -sf "http://127.0.0.1:$port/api/health" >/dev/null && break; sleep 2; done
done
echo "Done. The old values are kept in .env.bak-$stamp beside each file."
