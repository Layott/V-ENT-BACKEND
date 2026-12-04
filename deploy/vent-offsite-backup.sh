#!/bin/bash
# vent-offsite-backup.sh - copy the nightly backup OFF the box, to Google Drive, encrypted.
#
#   Cron (deploy/crontab.vent): 45 3 * * *, every day, after backup.sh at 03:00, as vent.
#
# Why this exists. On 14 November 2026 InterServer deleted the V-ENT server for an
# unpaid invoice ("Unfortunately no data exist"). Every backup went with it, because
# backup.sh wrote them to /srv/vent/backups on the same disk, and security/backups.md
# had listed that as open since September. A backup on the box survives a bad
# migration; it does not survive losing the box.
#
# Where it goes (CEO, 3 December 2026, inbox 609; "the backup must backup everyday
# please to google drive", inbox 619): Google Drive on vermillioninformation@gmail.com,
# replacing the Backblaze plan of 14 November. Two rclone remotes, both as vent:
#
#   gdrive    type drive, scope drive.file: rclone sees ONLY the files it created,
#             nothing else in that Drive or its Gmail.
#   offsite   type crypt over gdrive:vent-offsite-backups. Contents AND names are
#             encrypted on this box before they leave, because the copy carries
#             identity documents (private/) and every member's personal data (db/).
#             Without the two crypt passphrases the copy is unreadable, to Google
#             and to us: they live in C:\Users\Sweez\.ssh\vent-secrets.txt
#             (RCLONE_CRYPT_PASSWORD, RCLONE_CRYPT_SALT) and nowhere in git.
#
# Set up once (tasks/vps/REBUILD-2026-11-14.md, Phase 6):
#
#     rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlLmZpbGUifQ"   on a PC with a browser;
#                                                 the owner of the Drive signs in
#     rclone config create gdrive drive scope=drive.file token='<what authorize printed>'
#     rclone config create offsite crypt remote=gdrive:vent-offsite-backups \
#         password=<RCLONE_CRYPT_PASSWORD> password2=<RCLONE_CRYPT_SALT> --obscure
#     echo 'BUCKET=v-ent' > /srv/vent/offsite.conf        the top folder inside offsite:
#     /srv/vent/backend/deploy/vent-offsite-backup.sh      once by hand, read the last line
#
# What goes up:
#   db/        every db-*.sql.gz in /srv/vent/backups, copied, never overwritten. Dumps
#              older than OFFSITE_KEEP_DAYS (30) are removed from Drive, but only after
#              tonight's dump has been proved there, so a run of failed nights can
#              never empty it.
#   media/     /srv/vent/media, synced, so only what changed travels
#   private/   /srv/vent/private (identity documents), synced the same way.
#   A file deleted on the box is deleted from the copy too, which puts it in Drive's
#   trash, and Drive keeps trash for 30 days: that is the window to get it back. A
#   sync that would delete more than half of what the copy holds is REFUSED, so an
#   emptied folder on the box cannot empty the copy in one night.
#
# Drive is 15 GB, shared with that account's Gmail and Photos. Every run reads the
# free space; under OFFSITE_WARN_FREE_GB (2) it mails a warning and carries on, and
# when tonight's dump would not fit at all it fails before copying.
#
# Restore (any machine with rclone and the same two remotes):
#   rclone copy offsite:$BUCKET/db/<file> /srv/vent/backups/
#   rclone sync offsite:$BUCKET/media/   /srv/vent/media/
#   rclone sync offsite:$BUCKET/private/ /srv/vent/private/
#
# Proved by contents, never by exit code (feedback_backup_verified_by_contents): after
# the copy the newest dump's size in Drive must equal its size here, and Drive must
# hold at least as many media and private files as the box. Anything else fails,
# says why, and mails BACKUP_ALERT_EMAIL like backup.sh does.
#
# Not configured is a FAILURE, not a quiet skip. A skipped off-site copy is exactly
# the state that lost the platform, so it must be loud from the first night.
#
# tools/test-offsite-backup.sh runs this against a stand-in rclone, both ways.

set -euo pipefail

SRC=${BACKUP_DEST:-/srv/vent/backups}
MEDIA=${OFFSITE_MEDIA:-/srv/vent/media}
PRIVATE=${OFFSITE_PRIVATE:-/srv/vent/private}
CONF=${OFFSITE_CONF:-/srv/vent/offsite.conf}
REMOTE=${OFFSITE_REMOTE:-offsite}
ENV_FILE=${BACKUP_ENV_FILE:-/srv/vent/backend/.env}
SENDMAIL=${OFFSITE_SENDMAIL:-/usr/sbin/sendmail}
KEEP_DAYS=${OFFSITE_KEEP_DAYS:-30}
WARN_FREE_GB=${OFFSITE_WARN_FREE_GB:-2}

# BACKUP_ALERT_EMAIL, READ from .env, never sourced: .env is Django's file, and
# `DEFAULT_FROM_EMAIL=V-ENT <info@v-ent.co>` is a redirection to bash.
ALERT_TO=${BACKUP_ALERT_EMAIL:-}
if [ -z "$ALERT_TO" ] && [ -r "$ENV_FILE" ]; then
    line=$(grep -m1 '^BACKUP_ALERT_EMAIL=' "$ENV_FILE" || true)
    line=${line#*=}
    line=${line%\"}; line=${line#\"}
    line=${line%\'}; line=${line#\'}
    ALERT_TO=$(printf '%s' "$line" | tr -d '\r')
fi

notify() {
    local subject=$1 body=$2
    [ -n "$ALERT_TO" ] || return 0
    if [ ! -x "$SENDMAIL" ]; then
        echo "$(date -Is) WARNING: cannot alert $ALERT_TO, $SENDMAIL is not installed" >&2
        return 0
    fi
    "$SENDMAIL" -t <<MAILEOF || true
To: $ALERT_TO
From: V-ENT backup <no-reply@v-ent.co>
Subject: $subject

$body

Host:    $(hostname)
When:    $(date -Is)
Log:     /srv/vent/logs/offsite.log
MAILEOF
}

fail() {
    echo "$(date -Is) OFFSITE FAILED: $*" >&2
    notify "V-ENT off-site backup FAILED on $(hostname)" \
        "The nightly copy to Google Drive did not complete.

Reason: $*

The backups on the box are still there, but nothing new left the box tonight.
If the box is lost before this is fixed, so is everything since the last good
off-site copy."
    exit 1
}

warn() {
    echo "$(date -Is) OFFSITE WARNING: $*" >&2
    notify "V-ENT off-site backup WARNING on $(hostname)" \
        "Tonight's copy to Google Drive went through, but:

$*

Nothing has failed yet. It will, if this is left."
}

# Counts files under a local directory. 0 when it does not exist.
local_count() {
    if [ -d "$1" ]; then
        find "$1" -type f | wc -l | tr -d ' '
    else
        echo 0
    fi
}

# Reads one whole-number field out of rclone's JSON. rclone prints `size --json`
# packed and `about --json` indented ("free": 123, with a space), so the space is
# optional: the packed-only pattern read Drive's free space as unknown on the
# first night on the new box.
json_number() {
    { grep -oE "\"$1\": *[0-9]+" || true; } | grep -oE '[0-9]+$' | tail -1
}

# Counts objects under a remote path, from `rclone size --json`. 0 when absent.
remote_count() {
    local json
    json=$(rclone size "$1" --json 2>/dev/null) || { echo 0; return 0; }
    printf '%s' "$json" | json_number count
}

# A sync deletes from the copy whatever the box no longer has. Refuse one that
# would remove more than half of what the copy holds: that is an emptied or
# unmounted folder on the box, not a night's normal deletions.
guard_sync() {
    local dir=$1 dest=$2 here there
    here=$(local_count "$dir")
    there=$(remote_count "$dest")
    there=${there:-0}
    if [ "$there" -gt 20 ] && [ $((here * 2)) -lt "$there" ]; then
        fail "$dir holds $here files but the copy holds $there: syncing would delete more than half of it. If that is really intended, move the old copy aside by hand first"
    fi
}

# ------------------------------------------------------------------ preconditions
command -v rclone >/dev/null 2>&1 \
    || fail "rclone is not installed. Fix: the rclone .deb from downloads.rclone.org (the apt one is years old)"

# `grep -c ... || true`, never `grep -q`: -q exits on the first match, rclone
# takes SIGPIPE, and pipefail turns a FOUND remote into a failure (the backup.sh
# trap of 8 September).
FOUND=$(rclone listremotes 2>/dev/null | grep -cx "${REMOTE}:" || true)
[ "${FOUND:-0}" -ge 1 ] \
    || fail "there is no rclone remote called '$REMOTE'. Fix: rclone config, a crypt remote named $REMOTE over the Google Drive remote (see the top of this file)"

[ -r "$CONF" ] \
    || fail "$CONF is missing. Fix: echo 'BUCKET=v-ent' > $CONF"
BUCKET=$(grep -m1 '^BUCKET=' "$CONF" | cut -d= -f2- | tr -d '\r"'"'"' ' || true)
[ -n "$BUCKET" ] || fail "$CONF has no BUCKET= line. Fix: echo 'BUCKET=v-ent' > $CONF"

# `|| true` inside: under pipefail a missing $SRC would otherwise end the script
# here with no message at all, which is the one outcome this file exists to stop.
NEWEST=$({ find "$SRC" -maxdepth 1 -type f -name 'db-*.sql.gz' -printf '%T@ %p\n' 2>/dev/null || true; } \
    | sort -n | tail -1 | cut -d' ' -f2-)
[ -n "$NEWEST" ] \
    || fail "no db-*.sql.gz in $SRC, so backup.sh has not produced a dump. Read /srv/vent/logs/backup.log"
NAME=$(basename "$NEWEST")
LOCAL_SIZE=$(stat -c%s "$NEWEST")

# ------------------------------------------------------------------ Drive space
# `rclone about` on Drive: free is what is left of the 15 GB after Drive, Gmail and
# Photos. Unknown is logged, never taken as plenty.
FREE=$({ rclone about "$REMOTE:" --json 2>/dev/null || true; } | json_number free)
if [ -z "$FREE" ]; then
    echo "$(date -Is) note: could not read the free space on $REMOTE:" >&2
else
    [ "$FREE" -gt "$LOCAL_SIZE" ] \
        || fail "Google Drive is full: $FREE bytes free, tonight's dump is $LOCAL_SIZE. Free space in that account (Drive, Gmail, Photos) or move to a paid plan"
    FREE_GB=$((FREE / 1000000000))
    [ "$FREE_GB" -ge "$WARN_FREE_GB" ] \
        || warn "Google Drive has about $FREE_GB GB free (of 15, shared with that account's Gmail and Photos). The copy fails when it fills. Free space there, or move the account to a paid plan."
fi

# ------------------------------------------------------------------------ copy
rclone copy "$SRC" "$REMOTE:$BUCKET/db" --include 'db-*.sql.gz' --transfers 4 -q \
    || fail "copying the dumps to $REMOTE:$BUCKET/db failed"

for pair in "media:$MEDIA" "private:$PRIVATE"; do
    dest=${pair%%:*}
    dir=${pair#*:}
    [ -d "$dir" ] || continue
    guard_sync "$dir" "$REMOTE:$BUCKET/$dest"
    rclone sync "$dir" "$REMOTE:$BUCKET/$dest" --transfers 8 --fast-list -q \
        || fail "syncing $dir to $REMOTE:$BUCKET/$dest failed"
done

# ---------------------------------------------------------- verify the CONTENTS
REMOTE_SIZE=$({ rclone lsl "$REMOTE:$BUCKET/db/$NAME" 2>/dev/null || true; } | awk 'NR==1 {print $1}')
[ "${REMOTE_SIZE:-}" = "$LOCAL_SIZE" ] \
    || fail "$NAME is $LOCAL_SIZE bytes here but '${REMOTE_SIZE:-nothing}' in $REMOTE:$BUCKET/db"

MEDIA_HERE=$(local_count "$MEDIA")
MEDIA_THERE=$(remote_count "$REMOTE:$BUCKET/media")
[ "${MEDIA_THERE:-0}" -ge "$MEDIA_HERE" ] \
    || fail "the box has $MEDIA_HERE media files but the copy holds ${MEDIA_THERE:-0}"

PRIVATE_HERE=$(local_count "$PRIVATE")
PRIVATE_THERE=$(remote_count "$REMOTE:$BUCKET/private")
[ "${PRIVATE_THERE:-0}" -ge "$PRIVATE_HERE" ] \
    || fail "the box has $PRIVATE_HERE private files but the copy holds ${PRIVATE_THERE:-0}"

# ------------------------------------------------------ keep OFFSITE_KEEP_DAYS
# Only now, with tonight's dump proved in Drive. --min-age reads the dump's own
# time, which rclone copy carries over from the box.
rclone delete "$REMOTE:$BUCKET/db" --include 'db-*.sql.gz' --min-age "${KEEP_DAYS}d" -q \
    || warn "removing dumps older than $KEEP_DAYS days from $REMOTE:$BUCKET/db failed; Drive fills faster until it works"
DUMPS_THERE=$(remote_count "$REMOTE:$BUCKET/db")

echo "$(date -Is) offsite ok: $NAME ($LOCAL_SIZE bytes) in $BUCKET/db ($DUMPS_THERE dumps kept), media $MEDIA_THERE files, private $PRIVATE_THERE files, Drive free ${FREE:-unknown} bytes"
