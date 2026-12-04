# Database backups (owner rule R82)

One row per database. Schedule and retention are what the box is set to; "restore rehearsed on"
is the date somebody restored a backup into a scratch database and read rows back. Re-rehearse
every 90 days. `check-security --rule R82` reads this file.

| Database | Provider | Schedule | Retention | Backups go to | Restore rehearsed on | By |
|---|---|---|---|---|---|---|
| mysql (vent) | self-hosted MySQL on the InterServer VPS (vps3903624, 162.35.55.56 since 4 Dec 2026), dumped by `deploy/backup.sh` | daily 03:00 server time (cron), freshness check 11:00, off-site copy daily 03:45 (`deploy/vent-offsite-backup.sh`) | 14 days on the box (`find -mtime +14 -delete` in backup.sh); 30 days of dumps on Google Drive (`OFFSITE_KEEP_DAYS`), deleted media and private files 30 days in Drive trash | `/srv/vent/backups/db-YYYY-MM-DD-HHMM.sql.gz` on the box, media alongside, AND Google Drive on vermillioninformation@gmail.com, encrypted by rclone crypt (`offsite:v-ent/` db/, media/, private/) | 2026-12-04 (new box, from Google Drive: db-2026-12-04-0205 pulled back byte-identical, restore-check.sh "restore ok: 264 tables", vent_auth_users 1 row) | Claude, in session |

## The rehearsal on 30 September 2026

`db-2026-09-30-0300.sql.gz` (183,875 bytes) was restored into the scratch database `test_vent`
(the one database besides `vent` the application user may create) in 11 seconds, read back, and
dropped:

| Table | Restored | Live |
|---|---|---|
| vent_auth_users | 174 | 174 |
| vent_event_ticket | 1427 | 1427 |
| vent_auth_transaction | 27 | 27 |
| vent_tournament_tournament | 12 | 12 |
| vent_event_event | 6 | 6 |
| all tables | 227 | 227 |

How to do it again, on the box:

```
export MYSQL_PWD=$(grep "^DB_PASSWORD=" /srv/vent/backend/.env | cut -d= -f2-)
mysql -u vent -e "DROP DATABASE IF EXISTS test_vent; CREATE DATABASE test_vent CHARACTER SET utf8mb4;"
zcat /srv/vent/backups/db-<latest>.sql.gz | mysql -u vent test_vent
mysql -u vent -N -e "SELECT COUNT(*) FROM test_vent.vent_event_ticket"
mysql -u vent -e "DROP DATABASE test_vent;"
```

## 14 November 2026: the box and every backup on it were deleted

InterServer deleted the server (vps3562738, 162.35.101.16) for an unpaid invoice and confirmed
"no data exist". Every backup above went with it, because every one of them was on that disk. That
was the open item this section had carried since September, and it cost the whole platform's data.

What changed the same day (CEO, 14 November: off-site backups are the one exception to the 17 August
"everything on the VPS" rule):

- `deploy/vent-offsite-backup.sh` copies every dump, and syncs `/srv/vent/media` and
  `/srv/vent/private`, to a Backblaze B2 bucket at 03:45, then checks the newest dump's size in the
  bucket against the box and the file counts against the box. Not configured is a failure that mails
  `BACKUP_ALERT_EMAIL`, never a quiet skip. `tools/test-offsite-backup.sh` (check-all) proves it both
  ways; it was also run against real rclone 1.60 on Ubuntu 24.04 on 14 November.
- `deploy/crontab.vent` holds every scheduled line in git, held by `tools/check-crontab.py`.
- The bucket key is scoped to that one bucket, so the box cannot reach anything else in the account.

Before this row can claim a rehearsal on the new box: restore the newest dump FROM THE BUCKET into
`test_vent`, read the counts back, and write the date here. Steps in
`V-ENT/tasks/vps/REBUILD-2026-11-14.md`.

## 4 December 2026: off-site goes to Google Drive, encrypted

The CEO moved the off-site copy from Backblaze to Google Drive on vermillioninformation@gmail.com
(3 December, inbox 609) and asked for it every day (4 December, inbox 619). It runs daily at 03:45.

- Two rclone remotes on the box, as vent. `gdrive` is Drive with the `drive.file` scope, so rclone
  sees only the files it made, nothing else in that Drive or its mail. `offsite` is `crypt` over
  `gdrive:vent-offsite-backups`: contents and names are encrypted on the box before they leave.
  The two passphrases are in `C:\Users\Sweez\.ssh\vent-secrets.txt` (RCLONE_CRYPT_PASSWORD,
  RCLONE_CRYPT_SALT); without them the copy is unreadable, to Google and to us, so a second copy
  of them belongs somewhere the CEO keeps safe.
- The token came from `rclone authorize "drive"` on the office PC, the CEO signing in. It uses
  rclone's shared Google client, which rclone says is being retired during 2026. When it stops,
  the 03:45 run fails and mails BACKUP_ALERT_EMAIL. The fix is a Google Cloud OAuth client of our
  own (Desktop app, `drive.file` only, which needs no Google review) and one more sign-in.
- Drive is 15 GB shared with that account's Gmail and Photos. Every run reads the free space: under
  2 GB it mails a warning and carries on; if tonight's dump would not fit, it fails before copying.
- Dumps older than 30 days are removed from Drive, only after tonight's dump is proved there. A
  sync that would delete more than half of what the copy holds is refused.
- `tools/test-offsite-backup.sh` covers all of that both ways (12 cases); the old script fails 5.
- Rehearsed 4 December: the newest dump pulled back from Drive was byte-identical to the box copy
  and `deploy/restore-check.sh` restored 264 tables from it. It then refused, correctly, because the
  freshly built database had no users yet. Rerun at 02:07 the same night, after the first sign-up: "restore ok: 264 tables, 1 rows across the key tables".
  `restore-check.sh` needs the vent user to hold rights on `vent\_restore\_check\_%`; granted.

