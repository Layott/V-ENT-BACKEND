# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

---

## Non-Negotiable Rules (apply to every task)

1. **Verify before hand-off - no exceptions.** Build pass is not proof. Run migrations, run the server, hit every affected endpoint (curl or test client), confirm the envelope `{status, data, message}` stays correct, and watch the log for tracebacks. Re-test the exact path you fixed until the symptom is gone.
2. **Design parity at the API boundary.** Every new endpoint mirrors the shape and naming of existing V-ENT endpoints. Read `vent_tournament`, `vent_event`, `vent_auth` before introducing new field names - same auth pattern, same pagination, same status semantics.
3. **Use agents for parallel build work.** Default to dispatching agents when tasks are independent.
4. **Update `tasks/lessons.md` after every correction.** Prevent the same mistake twice.

---

## Companion Repos

| Repo | Path | Notes |
|------|------|-------|
| Frontend (Next.js) | `C:\Users\Sweez\Desktop\LAYO\CLAUDE\V-ENT\V-ENT-FRONTEND` | Calls this backend via `NEXT_PUBLIC_API_URL` |
| Backend (Django) | `C:\Users\Sweez\Desktop\LAYO\CLAUDE\V-ENT\V-ENT-BACKEND` | This repo |

**All API responses must follow the shape the frontend expects:**
```json
{ "status": "success" | "error", "data": {...}, "message": "..." }
```

**Auth:** The frontend passes `Authorization: Bearer <session_token>` on authenticated requests. `session_token` maps to `Users.login_session_token` (16-char field on the custom Users model), not a DRF Token. Verify it on every protected endpoint.

---

## Commands

```bash
# Run development server
python manage.py runserver

# Apply migrations
python manage.py migrate

# Create migrations after model changes
python manage.py makemigrations

# Django shell
python manage.py shell

# Install dependencies
pip install -r requirements.txt

# Create superuser
python manage.py createsuperuser
```

No test suite is configured.

---

## Project Overview

V-ENT Backend is a **Django 5.0.7 / Python 3.11.9** REST API for an esports/gaming community platform (Vermillion Entertainment) targeting the African market. Framework is Django REST Framework 3.15.2. Database is MySQL.

---

## Architecture

### Settings & Config
- `vent/settings.py` - Main Django settings. Database, installed apps, CORS, auth backends, media, social providers.
- `config.py` - SMTP config; `company_email` and `password` read from `COMPANY_EMAIL` / `COMPANY_EMAIL_PASSWORD` env vars.
- Required env vars (add to `.env`): `PAYSTACK_SECRET_KEY`, `VENT_COINS_PER_100_NGN` (default: 50 = 0.5 coins/NGN), `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ADMIN_PASSWORD` (legacy), `SECRET_KEY`, `DB_*`.
- `vent/urls.py` - Root router, mounts all app URL confs.

### App Map
| App | Mount | Status | Purpose |
|-----|-------|--------|---------|
| `vent_auth` | `/auth/` | **Active** | Users, profiles, social auth, games, teams, wallets, waitlist |
| `vent_tournament` | `/tournament/` | **Active** | Tournament CRUD, registration, matches |
| `vent_event` | `/event/` | **Active** | Events |
| `vent_team` | `/team/` | **Active** | Team management |
| `vent_anime` | - | **Stub** | In `INSTALLED_APPS`, no views or URLs |
| `vent_marketplace` | - | **Stub** | In `INSTALLED_APPS`, no views or URLs |
| `vent_anime` | - | **Stub** | In `INSTALLED_APPS`, no views or URLs |
| `vent_marketplace` | - | **Stub** | In `INSTALLED_APPS`, no views or URLs |

### Authentication Flow
1. **Custom backend** (`vent_auth/backends.py`): `EmailOrUsernameModelBackend` - allows login with email or username.
2. Custom `login_session_token` (16-char, stored on `Users` model) is generated on login and used by the frontend as the Bearer token. This is separate from DRF Token auth.
3. **Social auth** via `django-allauth` (Google OAuth2, Facebook). There is also a manual Google OAuth flow using `get_google_login_url` / `google_callback` / `verify_google_token`.
4. Email verification via `VerificationToken` model - 2-hour expiry, link sent via Gmail SMTP.
5. `dj-rest-auth` + DRF Token auth are installed but the frontend primarily uses `login_session_token` as Bearer.

### Important: Duplicate Teams Model
`Teams` is defined in **both** `vent_auth/models.py` and `vent_team/models.py`. They have different `related_name`s to avoid clashes (`vent_auth_teams` / `vent_team_teams`). The active app uses `vent_auth.Teams`. The `vent_team.Teams` is a near-duplicate. **Do not add new logic to `vent_team.Teams` without reconciling this.**

### Media & File Uploads
- `MEDIA_ROOT` → `media/` folder in project root.
- Uploads go to subfolders: `profile_pictures/`, `banners/`, `gallery/`, `team_logos/`, `team_banners/`, `tournament_logos/`, `tournament_banners/`, `event_logos/`, `event_banners/`, `game_logos/`, `achievements/`, `sponsor_logos/`.
- **Currently local storage.** Migration path → **AWS S3 via `django-storages`** (see External Services).

### Email
- Dev: Gmail SMTP via `config.py` (`smtp.gmail.com:465`) using app-specific password.
- Production target: **AWS SES** (see External Services).

---

## All API Endpoints

### `/auth/` - vent_auth

| Method | Path | Description |
|--------|------|-------------|
| POST | `/auth/signup/` | Register new user |
| GET | `/auth/verify/<uidb64>/<token>/` | Email verification link |
| POST | `/auth/login/` | Login (email or username + password) |
| POST | `/auth/logout/` | Logout |
| POST | `/auth/change-fullname/` | Update display name |
| POST | `/auth/change-email/` | Initiate email change |
| POST | `/auth/verify-new-email/` | Confirm new email with code |
| POST | `/auth/verify-token-2/` | Verify email token (flow 2) |
| POST | `/auth/forgot-password/send-token/` | Send password reset token |
| POST | `/auth/forgot-password/verify-token/` | Verify password reset token |
| POST | `/auth/forgot-password/change-password/` | Set new password after reset |
| POST | `/auth/send-code/` | Send verification code |
| POST | `/auth/save-username/` | Save username after signup |
| POST | `/auth/admin/login/` | Admin login (username+password → session_token) |
| GET | `/auth/admin/get-all-username-and-email/` | List all usernames + emails |
| GET | `/auth/admin/user-count/` | Total user count |
| GET | `/auth/admin/check-username-availability/` | Check if username is taken |
| GET | `/auth/admin/metrics/` | Platform metrics (users, tournaments, coins, disputes) |
| GET | `/auth/admin/users/` | Paginated user list (search, role/status filter) |
| GET | `/auth/admin/users/<id>/` | User detail with wallet + KYC + tournament history |
| PATCH | `/auth/admin/users/<id>/ban/` | Ban or unban user |
| PATCH | `/auth/admin/users/<id>/role/` | Assign role (user/organizer/admin) |
| DELETE | `/auth/admin/users/<id>/delete/` | Delete account (requires confirm=true) |
| GET | `/auth/admin/tournaments/` | All tournaments with open dispute count |
| GET | `/auth/admin/tournaments/<id>/` | Tournament detail with disputes + registrations |
| POST | `/auth/admin/tournaments/<id>/dispute/resolve/` | Resolve/dismiss a dispute |
| POST | `/auth/admin/tournaments/<id>/cancel/` | Cancel tournament + auto-refund fees |
| PATCH | `/auth/admin/matches/<id>/score/` | Admin score override |
| GET | `/auth/admin/payouts/pending/` | Pending withdrawal queue |
| POST | `/auth/admin/payouts/<id>/approve/` | Approve payout (blocks if not KYC verified) |
| POST | `/auth/admin/payouts/<id>/reject/` | Reject payout with reason |
| GET | `/auth/admin/kyc/pending/` | Pending KYC submissions |
| POST | `/auth/admin/kyc/<id>/approve/` | Approve KYC → sets wallet.kyc_verified=True |
| POST | `/auth/admin/kyc/<id>/reject/` | Reject KYC with reason |
| POST | `/auth/sign-in/start/` | What follows an email on the sign-in screen: password, google or create |
| POST | `/auth/edit-profile-info/` | Update profile (bio, DOB, etc.) |
| GET | `/auth/get-user-informations/` | Fetch full user profile |
| GET | `/auth/get-user-status/` | Check user account status |
| POST | `/auth/add-email-to-waitlist/` | Add email to waitlist |
| POST | `/auth/update-web-and-social-links/` | Update social/website links |
| POST | `/auth/social-auth/` | Social auth entry point |
| POST | `/auth/edit-favorite-games/` | Update favorite games list |
| POST | `/auth/resend-link/` | Resend email verification link |
| POST | `/auth/resend-forgot-password-token/` | Resend password reset token |
| GET | `/auth/get-google-login-url/` | Get Google OAuth redirect URL |
| GET | `/auth/google-callback/` | Google OAuth callback handler |
| POST | `/auth/verify-google-token/` | Verify Google ID token |
| POST | `/auth/upload-images/` | Upload profile/gallery images |
| GET | `/auth/get-user-gallery/` | Get user's gallery images |
| DELETE | `/auth/delete-gallery-image/` | Delete a gallery image |
| GET | `/auth/wallet/balance/` | VENT COINS balance + kyc_verified + pending_withdrawal |
| GET | `/auth/wallet/transactions/` | Paginated transaction history |
| POST | `/auth/wallet/topup/initiate/` | Paystack initialize → authorization_url + reference |
| POST | `/auth/wallet/topup/verify/` | Verify Paystack payment → credit VENT COINS |
| POST | `/auth/wallet/send/` | Send VENT COINS to another user (PIN required) |
| POST | `/auth/wallet/pin/verify/` | Verify wallet PIN |
| POST | `/auth/wallet/pin/set/` | Set or change wallet PIN |
| POST | `/auth/wallet/deduct/` | Deduct VENT COINS for tournament registration fee |
| POST | `/auth/wallet/withdraw/initiate/` | Request fiat withdrawal (KYC + PIN required) |
| GET | `/auth/wallet/withdraw/status/` | Withdrawal request history |
| POST | `/auth/wallet/kyc/submit/` | Upload KYC document for admin review |
| GET | `/auth/wallet/kyc/status/` | KYC verification status |
| - | `/auth/dj-rest-auth/` | dj-rest-auth built-in routes |
| POST | `/auth/dj-rest-auth/google/` | Google login via dj-rest-auth |
| - | `/auth/accounts/` | django-allauth routes |

### `/tournament/` - vent_tournament

| Method | Path | Description |
|--------|------|-------------|
| POST | `/tournament/create-tournament/` | Create tournament (supports draft) |
| GET | `/tournament/search-tournament/` | Search by name/game/location/access |
| POST | `/tournament/join-tournament/` | Register for tournament (auto-deducts fee for paid) |
| POST | `/tournament/register-tournament/` | Alias for join-tournament |
| GET | `/tournament/get-all-tournaments/` | List all published tournaments (featured/new/by_game) |
| GET | `/tournament/view-tournament/<int:tournament_id>/` | Get tournament details |
| GET | `/tournament/view-user-drafted-tournaments/` | Get current user's draft tournaments |
| GET | `/tournament/get-tournament-participants/<int:tournament_id>/` | Participants tab |
| GET | `/tournament/get-tournament-brackets/<int:tournament_id>/` | Bracket rounds + matches |
| POST | `/tournament/update-bracket/<int:tournament_id>/` | Organizer: set match score + winner |
| GET | `/tournament/get-organizer-tournaments/` | All organizer's tournaments with status badge |
| DELETE | `/tournament/delete-draft/<int:tournament_id>/` | Delete own draft |
| PUT | `/tournament/edit-tournament/<int:tournament_id>/` | Edit any field on own tournament |

### `/event/` - vent_event

| Method | Path | Description |
|--------|------|-------------|
| POST | `/event/create-event/` | Create event |
| GET | `/event/get-all-events/` | List all events |

### `/team/` - vent_team

| Method | Path | Description |
|--------|------|-------------|
| POST | `/team/create-team/` | Create team |
| GET | `/team/get-team-details/<int:team_id>/` | Get team details |
| POST | `/team/transfer-ownership/` | Transfer team ownership |
| POST | `/team/assign-new-role/` | Assign member role |
| POST | `/team/remove-member/` | Remove team member |

---

## All Models and Fields

### `vent_auth` - models.py

**`Users`** (custom AbstractUser)
```
user_id              AutoField PK
full_name            CharField(148) null
username             CharField(128) unique
email                EmailField
password             CharField(256) null
country              CharField(256) null
state                CharField(256) null
login_session_token  CharField(16) null      ← frontend Bearer token
login_session_created_at  DateTimeField null
signup_type          CharField(32) default='normal'  # normal|google|facebook
provider_id          CharField(256) null
tst                  CharField(44) null
social_id            CharField(100) null
+ all AbstractUser fields (is_active, is_staff, date_joined, etc.)
```

**`UserProfile`**
```
profile_id       AutoField PK
user             FK(Users) CASCADE
profile_picture  ImageField(profile_pictures/)
date_of_birth    DateField null
banner           ImageField(banners/) null
description      CharField(140) null
penalty_point    IntegerField default=0
```

**`UserInterests`**
```
user       FK(Users) CASCADE
interests  CharField(30)
```

**`UserGallery`**
```
user        FK(Users) CASCADE
image       ImageField(gallery/) null
date_added  DateTimeField auto_now_add
```

**`VerificationToken`**
```
user_email  EmailField unique
token       CharField(64)
created_at  DateTimeField auto_now_add
```
`is_valid()` → expires after 120 minutes.

**`UserCommunity`**
```
user          FK(Users) CASCADE
is_gamer      BooleanField default=False
is_anime_enth BooleanField default=False
```

**`Genres`**
```
genre_id    AutoField PK
genre_name  CharField(40)
```

**`Games`**
```
game_id      AutoField PK
game_title   CharField(40) unique
description  TextField null
logo         ImageField(game_logos/) null
```

**`Achievement`**
```
name         CharField(100)
description  TextField null
logo         ImageField(achievements/) null
awarded_to   M2M(Users, related_name='achievements')
```

**`UserGameStats`**
```
user   FK(Users) CASCADE
game   FK(Games) CASCADE
kills  IntegerField default=0
```
`add_kills(n)` → auto-awards "100 Kills" achievement.

**`UserGenre`**
```
user   FK(Users) CASCADE
genre  FK(Genres) CASCADE
```

**`FavoriteGames`**
```
user  FK(Users) CASCADE
game  FK(Games) CASCADE
```

**`Teams`** (in vent_auth - the active one)
```
team_id                   AutoField PK
team_name                 CharField(60) unique
team_logo                 ImageField(teams_logos/) null
team_banner               ImageField(teams_banners/) null
game                      FK(Games) CASCADE, related_name='vent_auth_teams'
description               TextField
allow_membership_requests BooleanField default=True
creation_date             DateField default=now
team_creator              FK(Users) CASCADE, related_name='vent_auth_created_teams'
team_owner                FK(Users) CASCADE, related_name='vent_auth_owned_teams'
penalty_points            IntegerField
number_of_members         IntegerField
```

**`TeamProfile`** (vent_auth version)
```
team_profile_id   AutoField PK
team              OneToOne(Teams) CASCADE
matches           IntegerField default=0
tournament_played IntegerField default=0
```

**`TeamMembers`** (vent_auth version)
```
team_member_id  AutoField PK
team            FK(Teams) CASCADE
user            FK(Users) CASCADE
is_captain      BooleanField default=False
join_date       DateField default=now
```

**`GameAccount`**
```
game_account_id  AutoField PK
user             FK(Users) CASCADE
game             FK(Games) CASCADE
game_username    CharField(20)
```

**`Organization`**
```
org_id      AutoField PK
org_name    CharField(148) unique
org_creator FK(Users) CASCADE, related_name='created_organizations'
org_owner   FK(Users) CASCADE, related_name='owned_organizations'
```

**`UserWallet`**
```
user_wallet_id   CharField(10) PK
user             OneToOne(Users) CASCADE, related_name='wallet'
wallet_balance   DecimalField(14,2) default=0  ← hundredths of a coin, see coins.py
pin_hash         CharField(128) null   ← hashed 4-digit PIN via make_password
kyc_verified     BooleanField default=False
```

**`TeamWallet`**
```
team_wallet_id   CharField(10) PK
team             OneToOne(Teams) CASCADE, related_name='wallet'
wallet_balance   DecimalField(14,2) default=0  ← hundredths of a coin, see coins.py
team_wallet_pin  IntegerField null
```

**`OrgWallet`**
```
org_wallet_id   CharField(10) PK
org             OneToOne(Organization) CASCADE, related_name='wallet'
wallet_balance  DecimalField(14,2) default=0
org_wallet_pin  IntegerField null
```

**`SocialLink`**
```
user   FK(Users) CASCADE, related_name='social_links'
title  CharField(100)
url    URLField(200)
```

**`Waitlist`**
```
email        EmailField unique
is_notified  BooleanField default=False
join_date    DateTimeField auto_now_add
```

**`Transaction`**
```
id          AutoField PK
wallet      FK(UserWallet) CASCADE, related_name='transactions'
type        CharField(20) choices: top_up|deduction|prize|send|receive|withdrawal|refund
amount      DecimalField(14,2)  ← positive=credit, negative=debit, hundredths of a coin
description CharField(255)
status      CharField(20) choices: pending|completed|failed|cancelled
reference   CharField(255) blank  ← Paystack reference
tournament  FK('vent_tournament.Tournament') null, related_name='transactions'
created_at  DateTimeField auto_now_add
```

**`WithdrawalRequest`**
```
id              AutoField PK
wallet          FK(UserWallet) CASCADE, related_name='withdrawals'
amount          IntegerField  ← VENT COINS
bank_name       CharField(100)
account_number  CharField(20)
account_name    CharField(100)
status          CharField(20) choices: pending|approved|rejected|processing|completed
admin_note      TextField blank
requested_at    DateTimeField auto_now_add
processed_at    DateTimeField null
```

**`KYCDocument`**
```
id              AutoField PK
user            FK(Users) CASCADE, related_name='kyc_documents'
document_type   CharField(50) choices: national_id|passport|drivers_license
document_image  ImageField(kyc/)
status          CharField(20) choices: pending|approved|rejected
rejection_reason TextField blank
submitted_at    DateTimeField auto_now_add
reviewed_at     DateTimeField null
```

**`AdminAction`** (audit log)
```
id           AutoField PK
admin        FK(Users) CASCADE, related_name='admin_actions'
action_type  CharField(50)  ← 'ban_user', 'approve_payout', 'resolve_dispute', etc.
target_model CharField(50)
target_id    CharField(100)
reason       TextField blank
metadata     JSONField default=dict
performed_at DateTimeField auto_now_add
```

---

### `vent_tournament` - models.py

**`Tournament`**
```
tournament_id           AutoField PK
tournament_title        CharField(148)
tournament_game         FK(Games) CASCADE
game_mode               CharField(50) null
tournament_logo         ImageField(tournament_logos/)
tournament_banner       ImageField(tournament_banners/)
tournament_description  TextField null
tournament_rules        TextField null
bracket_type            CharField(50) default='Single Elimination'
tournament_creator      FK(Users) CASCADE, related_name='tournament_creator'
tournament_organization FK(Organization) CASCADE null
start_date_and_time     DateTimeField
end_date_and_time       DateTimeField
tournament_visibility   CharField choices: public|private|protected
tournament_type         CharField choices: online|physical|hybrid
tournament_location     CharField(255) null
virtual_link            URLField null
team_size               PositiveIntegerField default=1
player_size             IntegerField null
min_number_of_teams     IntegerField null
max_number_of_teams     IntegerField null
prize_type              CharField choices: distributed|winner_takes_all|no_prize
tournament_access       CharField choices: team|individual|team_and_individual
entry_fee               CharField choices: Paid|Free
entry_fee_price         DecimalField(10,2) default=0.00
facebook_link           URLField null
twitter_link            URLField null
instagram_link          URLField null
youtube_link            URLField null
twitch_link             URLField null
kick_link               URLField null
tiktok_link             URLField null
bigolive_link           URLField null
sponsors                M2M(Sponsors)
interaction_count       PositiveIntegerField default=0
is_draft                BooleanField default=True
```

**`TournamentPrizeDistribution`**
```
id          AutoField PK
tournament  FK(Tournament) CASCADE, related_name='prize_distributions'
position    IntegerField
prize       DecimalField(10,2)
extras      CharField(40)
```

**`Sponsors`**
```
sponsor_id        AutoField PK
name              CharField(255)
sponsor_type      FK(ContentType) CASCADE null   ← GenericFK
sponsor_id_object PositiveIntegerField null
logo              ImageField(sponsor_logos/) null
website           URLField null
```

**`RegisteredTeams`**
```
tournament_id  FK(Tournament) CASCADE, related_name='registered_teams'
team_id        FK(Teams) CASCADE
```

**`Match`**
```
match_id              AutoField PK
tournament            FK(Tournament) CASCADE, related_name='matches'
match_check_in_time   TimeField
match_check_in_date   DateField
match_check_in_started BooleanField default=False
match_check_in_ended   BooleanField default=False
```

**`UnconfirmedTeams`**
```
id      AutoField PK
team_id FK(Teams) CASCADE
```

**`TournamentRegistration`**
```
id               AutoField PK
tournament       FK(Tournament) CASCADE, related_name='registrations'
team             FK(Teams) CASCADE null  ← one of team/user is set
user             FK(Users) CASCADE null
status           CharField(20) choices: pending|confirmed|disqualified|withdrawn
registered_at    DateTimeField auto_now_add
entry_fee_paid   BooleanField default=False
payment_reference CharField(255) blank
```
`unique_together`: (tournament, team) and (tournament, user) - partial constraints.

**`BracketMatch`**
```
id             AutoField PK
tournament     FK(Tournament) CASCADE, related_name='bracket_matches'
round_number   PositiveIntegerField
match_number   PositiveIntegerField
participant_1  FK(TournamentRegistration) null, related_name='matches_as_p1'
participant_2  FK(TournamentRegistration) null, related_name='matches_as_p2'
winner         FK(TournamentRegistration) null, related_name='matches_won'
score_p1       IntegerField default=0
score_p2       IntegerField default=0
status         CharField(20) choices: scheduled|in_progress|completed|bye
scheduled_at   DateTimeField null
completed_at   DateTimeField null
```
Ordered by `round_number`, `match_number`.

**`TournamentDispute`**
```
id               AutoField PK
tournament       FK(Tournament) CASCADE, related_name='disputes'
match            FK(BracketMatch) null, related_name='disputes'
raised_by        FK(Users) CASCADE, related_name='disputes_raised'
description      TextField
evidence         JSONField default=list  ← list of image URLs / notes
status           CharField(20) choices: open|under_review|resolved|dismissed
resolution_note  TextField blank
created_at       DateTimeField auto_now_add
resolved_at      DateTimeField null
```

---

### `vent_event` - models.py

**`Event`**
```
event_id         AutoField PK
name             CharField(40)
game             FK(Games) CASCADE, related_name='events'
creator          FK(Users) CASCADE
created_at       DateTimeField auto_now_add
last_updated     DateTimeField auto_now
event_type       CharField(8)   # physical|virtual|hybrid
desc             CharField(140)
entry_fee        DecimalField(10,2)
reg_start_date   DateTimeField
reg_end_date     DateTimeField
event_date       DateField
start_time       TimeField
end_time         TimeField
location         CharField(255) null
event_link       CharField(255) null
logo             ImageField(event_logos/) null
banner           ImageField(event_banners/) null
is_active        BooleanField default=True
interaction_count PositiveIntegerField default=0
```

**`Sponsor`** (vent_event - event-specific, different from vent_tournament.Sponsors)
```
sponsor_id  AutoField PK
event       FK(Event) CASCADE, related_name='sponsors'
name        CharField(100)
logo        ImageField(sponsor_logos/)
```

**`SocialLink`** (vent_event - event-specific)
```
social_link_id  AutoField PK
event           FK(Event) CASCADE, related_name='social_links'
platform        CharField(50)
url             URLField
```

---

### `vent_team` - models.py

**`Teams`** (duplicate of vent_auth.Teams - see Known Issues)
```
team_id                   AutoField PK
team_name                 CharField(60) unique
team_logo                 ImageField(teams_logos/) null
team_banner               ImageField(teams_banners/) null
game                      FK(Games) CASCADE, related_name='vent_team_teams'
description               TextField
allow_membership_requests BooleanField default=True
creation_date             DateField default=now
team_creator              FK(Users) CASCADE, related_name='vent_team_created_teams'
team_owner                FK(Users) CASCADE, related_name='vent_team_owned_teams'
penalty_points            IntegerField
number_of_members         IntegerField
```

**`TeamProfile`** (richer than vent_auth version - adds country + social links)
```
team_profile_id  AutoField PK
team             FK(Teams) CASCADE
country          CharField(40)
facebook_link    URLField null
twitter_link     URLField null
instagram_link   URLField null
youtube_link     URLField null
twitch_link      URLField null
kick_link        URLField null
```

**`TeamInterests`**
```
team       FK(Teams) CASCADE
interests  CharField(40)
```

**`TeamMembers`** (richer than vent_auth version - has full role choices)
```
team    FK(Teams) CASCADE
member  FK(GameAccount) CASCADE
role    CharField choices: captain|vice_captain|member|coach|manager|analyst
```

---

## External Services

This backend integrates with or is planned to integrate with the following services. Before suggesting alternatives, check if one of these already covers the need.

| Service | Purpose | Status |
|---------|---------|--------|
| **AWS RDS MySQL** | Production database (replaces localhost MySQL) | Planned |
| **AWS S3** | Media/file storage via `django-storages` - buckets: `v-ent-media` (public), `v-ent-private` (private) | Planned |
| **AWS CloudFront** | CDN in front of S3 | Planned |
| **AWS SES** | Transactional email (replaces Gmail SMTP) | Planned |
| **AWS ElastiCache (Redis)** | Celery broker + Django cache backend | Planned |
| **AWS EC2** | Hosting - t3.small, runs Django + Celery + Daphne | Planned |
| **Paystack** | Payment flows, Nigerian gateway. Never simulate payments. | **Wired** |
| **Flutterwave** | Beside Paystack at every door that takes money (CEO, 29 September 2026: "lets take all options available"). Hosted checkout with every method on the account; `vent_auth/flutterwave.py`; webhook `/auth/flutterwave/webhook/` with `FLW_SECRET_HASH`; env `FLW_SECRET_KEY`, `FLW_PUBLIC_KEY`, `FLW_SECRET_HASH`. Test keys never take money in production. | **Wired** |
| **Firebase Admin SDK** | Push notifications (FCM) | Planned |
| **ipinfo.io** | IP geolocation, consulted before the local DB-IP file when `IPINFO_TOKEN` is set. Answers cached per address for 30 days, so the 50k/month free tier is 50k distinct addresses. Never used to write a city onto a profile - see `vent_auth/ipinfo.py` | **Wired** |
| **Sentry** | Error tracking | Planned |
| **PostHog** | Analytics | Planned |

> **AWS-first rule:** Use AWS services where possible - covered by $1,000 AWS credit budget (~$61-66/month, ~15 months).
>
> Reference: `docs/V-ENT_External_Tools_and_Services.md` in the frontend repo for the full external services doc.

---

## Build Priority

| Phase | Scope | Status |
|-------|-------|--------|
| **Phase 1 MVP** | Tournament brackets + join/leave, production/streaming integration (OBS/VMIX/Streamlabs), wallet system (buy/send VENT COINS, payouts), admin dashboard (user mgmt, tournament oversight, payout approval) | 🟡 Backend complete - frontend wiring + production/streaming integration remaining |
| **Phase 2** | Events + ticketing + tournament-event linking + vendor shop system | Not started |
| **Phase 3** | E-Commerce Shop (Vent Shop) | Not started |
| **Phase 4** | Marketplace (Vermillion City) | Not started |
| **Phase 5** | Anime Features (manga, AMV, co-reading) | Not started |
| **Phase 6** | Wager System - build LAST, legal review required first | Not started |

Admin dashboard must ship in Phase 1 MVP. Do not start Phase 2 until Phase 1 is stable.

---

## Verification Protocol

Every new endpoint or model must follow one of these tracks before it's considered done:

- **Track A (Frontend Figma screen exists):** Confirm API contract with frontend Figma spec → Build endpoint → Test with frontend → Mark **VERIFIED**
- **Track B (New feature, no Figma):** Define request/response shape → Get approval → Build → Integration test with frontend → Mark **VERIFIED (SELF-DESIGNED)**
- **Track C (Backend/infrastructure only):** Standard code review, no frontend integration needed → Mark **VERIFIED**

Never build an endpoint that is not coordinated with the frontend contract in `src/constants/vent.js` (frontend repo).

---

## Known Issues

### Security - All resolved ✓
Issues 1-8 (hardcoded secrets, DEBUG, ALLOWED_HOSTS, CORS wildcard, no .env) have all been fixed. All secrets are now in `.env` (never committed). See git log for details.

### Model / Data Issues - All resolved ✓
- #9 Duplicate `Teams` model - fixed: `vent_team` now imports from `vent_auth`
- #10 `UnconfirmedTeams.match_id` PK - renamed to `id` (migration 0007)
- #11 Split `TeamProfile` - merged all fields into `vent_auth.TeamProfile` (migration 0015)
- #12 `wallet_balance` and `Transaction.amount` are `DecimalField(14, 2)` since 30 September 2026 (CEO: "people should be able to send amounts under N1000"). A coin splits into hundredths (0.01 VC = 10 naira). Read, print and JSON-encode amounts through `vent_auth/coins.py`. Prices, fees, top ups and withdrawals stay whole coins
- #13 `UserProfile.date_of_birth` missing `blank=True` - fixed (migration 0016)
- #14 `Users.email` not `unique=True` - fixed (migration 0014)

### Settings Issues - All resolved ✓
- #15 Double `SOCIALACCOUNT_PROVIDERS` - merged into single block
- #16 Hardcoded email credentials - moved to `.env`

### Architecture Issues

20. **Celery configured but no tasks defined** - `celery` and `redis` are installed. No `celery.py` or `tasks.py` exists in any app. Infrastructure is ready but no background jobs are wired up yet.
21. **`imports/` folder** - re-export shim used by `vent_event/views.py` and `vent_tournament/views.py`. Its `__init__.py` re-exports `api_view`, `Response`, `status`, `get_object_or_404`, `datetime`, and `transaction` so those views can write `from imports import ...` instead of multiple direct imports. Not broken, but unconventional - new views should import directly from their source packages.
22. **`verify_token_2` uses Selenium** - this legacy function (now in `views_auth.py`) opens a Chrome browser on the server during email verification. It is unused/dead code and should be removed when the old signup flow is officially retired.

---

## Key Conventions

- Views are function-based with `@api_view` decorators throughout.
- `vent_auth/views.py` is a re-export shim - actual logic lives in:
  - `views_helpers.py` - `send_email`, `generate_session_token`, `create_user_wallet`, `create_default_profile_picture`, `generate_unique_username`, `download_image_from_url`
  - `views_auth.py` - signup, login, logout, email verification, password reset
  - `views_profile.py` - profile CRUD, game accounts, community, teams, social links, favorite games
  - `views_social.py` - Google/Facebook OAuth (`GoogleLogin`, `social_auth`, `verify_token`, etc.)
  - `views_gallery.py` - `upload_images`, `get_user_gallery`, `delete_gallery_image`
  - `views_wallet.py` - `send_funds`
  - `views_admin.py` - `admin_login`, `get_all_username_and_email`, `add_email_to_waitlist`, etc.
- Wallet objects (`UserWallet`, `TeamWallet`) are created automatically via `create_user_wallet()` in `views_helpers.py` - do not create them manually.
- Profile pictures are auto-generated from user initials using PIL when no image is uploaded.
- URL names use `snake_case` strings. No `reverse()` name lookups enforced.
- Tournament `is_draft=True` by default - must be explicitly published.
- All apps' `urls.py` append `static(settings.MEDIA_URL, ...)` - this is a dev-only pattern; it won't serve files in production with a real web server.

---

## 🛑 HARD RULE - Design: no hairline borders, no glow (owner, 2026-08-17)

Two bans. Absolute. Every project, every framework, every component. Applies to code I write AND designs I propose.

### Ban 1 - No hairline / outlined anything

Never build structure out of 1px strokes. Banned shapes:

- **outlined card** - thin line rectangle drawn around content
- **outlined pill / chip** - filter chips with a ring (`All games`, `Streams`, `Teams`, ...)
- **divider / rule** - line between rows, list items, or sections
- **dashed placeholder box** - dashed outline empty state ("No events match your filters.")
- any empty state or section that is just a thin-line rectangle with centered text

Grep-level ban (CSS, Tailwind, RN, SwiftUI, Flutter):
`border`, `border-t|b|l|r`, `border-1`, `1px solid`, `border-dashed`, `divide-x`, `divide-y`, `ring-1`, `ring-2`, `outline: 1px`, `<hr>`, `Divider`, `BorderSide`, `.border(...)`, `stroke` on container frames.

Build hierarchy with **surface + space**, not lines:

| Instead of | Use |
|---|---|
| outlined card | filled surface, bg one step off the page bg, radius 12-16px, no stroke |
| outlined chip | filled chip (muted bg). Selected = stronger fill + text color. Never a ring |
| divider line | whitespace, or a background step between sections |
| dashed empty box | centered muted text on the page bg, or a filled muted surface. No dashes |
| `<hr>` | more margin |
| table row lines | zebra fill or row padding |

Only exceptions: `:focus-visible` a11y focus ring (required, keep it), native form controls the platform draws itself, and an explicit user request for a border in that specific spot.

### Ban 2 - No glow or halos

Never: glowing dots or orbs, neon halos, animated gradient blobs, blurred color bloom behind elements (a decorative blurred orb or blob of colour). They always end up glowing, and it looks cheap.

**Allowed since 22 December 2026** (owner: "remove the no pulse rule" and "remove the no blur background rule"):

- **Pulse.** A pulse, ping or breathing beat (scale or opacity), once to confirm (saved, added, sent) or repeating on a live or status dot. The dot itself stays flat: no glow ring, no neon, no coloured shadow. It stops under `prefers-reduced-motion`.
- **Background blur.** `backdrop-filter: blur()` and `backdrop-blur-*` behind a modal, sheet, drawer, menu or sticky bar, and frosted panels. Text on a blurred surface still meets contrast. A blurred decorative orb or blob of colour is still banned, because that is glow.

Grep-level ban:
`box-shadow: 0 0 <n> <color>`, `shadow-[0_0_...]`, `drop-shadow(0 0`, colored `text-shadow`, `filter: blur()` on decorative orbs, `blur-2xl` / `blur-3xl` background circles, `@keyframes glow|shimmer`, `shadow-<color>-500/50`.

Replacements:
- live / status indicator: solid flat dot (it may pulse), or a text label plus color. Never a glow ring
- emphasis: color, weight, size, fill. Not light bloom
- shadows: neutral black elevation only (soft, downward, low opacity). Never colored, never centered bloom

### Pre-ship check

Screenshot the page (desktop + mobile). If any rectangle is drawn by a thin line, or anything glows, fix it before showing the user. Both bans outrank any design skill, template, or component library default.

---

## 🛑 HARD RULE - No vibecoded look (owner, 2026-08-17)

Source: aj.on.ai reel, "30 reasons your site looks vibecoded". If a stranger can tell an LLM generated the UI in 3 seconds, it is wrong. Redo it. Sits on top of the hairline-border + glow bans, never replaces them.

### A. Color and light - BANNED

- harsh gradients (hero washes, button gradients, big multi-hue sweeps)
- rainbow coloring (multi-hue accents with no system)
- purple + black as the default palette. Also the violet/indigo-on-dark AI look
- neon colors and neon accents
- generic pastel palette (baby blue / blush pink / mint / butter card sets)
- radial orbs, blurred color blobs, aurora backgrounds
- **neon or glowing "live" dot** (a dot with a glow ring, a coloured halo or a neon colour). A solid flat dot, which may pulse since 22 December 2026, or a text label. No glow, ever

Use instead: one committed brand hue, neutrals doing most of the work, colors carrying meaning (live, win, loss, alert), flat fills.

### B. Layout cliches - BANNED

- 3 feature cards in a row
- bento grid
- dot-grid or graph-paper background
- 3-tier pricing table (good / better / best columns)
- fake terminal window mock
- colored left stripe / accent bar on cards and callouts
- checkmark bullet lists
- outlined cards, ring chips, divider lines, dashed empty boxes (see the hairline ban)

Use instead: layouts driven by the real content and its hierarchy. Asymmetry is allowed. Different section shapes per section.

### C. Icons and type - BANNED

- default Lucide icon set dropped in unchanged
- sparkle / star "AI" icons
- emoji used as UI (icons, bullets, status, buttons). Emoji in real user content is fine
- Inter, Geist, Space Grotesk as the default typeface

Use instead: a chosen type pairing with a real reason behind it, and an icon set that matches the product weight (or the platform's own set). If no direction is given, ask before picking.

### D. Copy - BANNED

- em dashes and en dashes (already a global hard rule)
- "it's not X, it's Y" construction, and its cousins ("not just a Z, but a W")
- fake testimonials, fake logo walls, invented stats or user counts
- filler marketing voice with no concrete claim

Use instead: real names, real numbers, real quotes. If it does not exist yet, say what the thing does in plain words.

### E. Surface and depth - BANNED

- pure white (`#fff`) page background. Also pure black (`#000`)
- drop shadows sprinkled on everything
- one soft corner radius applied uniformly to every element

Use instead: off-white or a real dark surface, a small radius scale used with intent (small elements small radius, big surfaces bigger), elevation only where something genuinely floats. Background blur behind overlays and frosted panels are allowed since 22 December 2026 (owner; Ban 2 above).

### F. Motion - BANNED

- hover animation on everything (lift, scale, glow, translate)
- animated arrows, marching chevrons, bouncing CTAs
- sparkle / shimmer effects

Use instead: instant state changes (fill, color, weight) for hover. Motion only for real feedback: opening, closing, loading, arriving, confirming (a pulse is allowed since 22 December 2026). Respect `prefers-reduced-motion`. Exception: an overlay for OBS never reads `prefers-reduced-motion` (owner, 11 December 2026: a venue PC with Windows animations off froze the pack on air).

### G. Missing pieces that scream vibecoded - REQUIRED

- **real product demo**: real screenshots, real data, real video. Not a mock frame with placeholder text
- **loading, empty, and error states**: skeletons or a real loader, a written empty state, a real error path. Every list and page
- **Terms of Service** and **Privacy Policy** pages that exist and are linked, on anything public facing
- real content everywhere. No lorem ipsum, no `Feature One`, no placeholder avatars shipped
- **a reviews section** on every page that sells or shows a product, game, event, tournament, venue, shop item or service (R90, owner, 22 December 2026): real reviews only, one Reviews model, a written empty state

### Pre-ship check

Ask: could this be any AI-generated landing page from this year? If yes, it is not done. Screenshot desktop + mobile, walk the list above, fix every hit before showing the user.

See the slug rule in ../CLAUDE.md: no numeric id in any user-visible URL. New models get `slug`, `sync_slug()` in `save()`, and `resolve_or_redirect()` at the view. Nameless things get an opaque token, never the primary key.

Every new feature ships SEO and en/fr/pt translation in the same commit, and there is one model per concept - see the two rules at the end of ../CLAUDE.md.
