![FleetBook](docs/fleetbook-banner.png)

# FleetBook

Self-hosted, mobile-first Progressive Web App (PWA) designed to replace paper logbooks for shared vehicle fleets—managing multi-segment trips, dashboard/receipt photos, Full-to-Full fuel cost accounting, rental mileage allowances, push notifications, and deterministic group settlements.

Designed with an **Apple iOS 27 / macOS 27 Liquid Glass** interface (Translucent Navigation Layer + high-contrast Content Layer in Light, Dark, and System Auto modes).

---

## 1. Key Features

- **Zero Trust Authentication**: Delegated to **Cloudflare Access** with cryptographic JWT verification via JWKS (`Cf-Access-Jwt-Assertion`), plus mock auth mode (`ENV=dev`) for local development.
- **Liquid Glass Cross-Platform UI**:
  - **Mobile-first**: 5-slot floating glass bottom bar with a centered `+` Quick Action Sheet (*Start Trip*, *Retroactive Trip*, *Log Refuel*, *Report Issue*), compact one-handed modals, iOS Inset Grouped stacked lists (`<= 768px`), and custom iOS Alert / Action Sheets (`role="alertdialog"`).
  - **Desktop (macOS 27 style)**: Floating rounded glass sidebar (`24px` radius), capsule toolbar, full tables, Chart.js analytics, and full accessibility fallbacks (`prefers-reduced-transparency`, `prefers-contrast`, `prefers-reduced-motion`).
  - Browser history subpage routing (`/`, `/flotta`, `/viaggi`, `/rifornimenti`, `/foto`, `/contabilita`, `/report`, `/manutenzione`, `/utenti`, `/profilo`).
- **Multi-Group Workspaces & Offline ("Accounting-Only") Users**:
  - Isolated **Group Accounts** (trips, assigned vehicles, refuels, budgets, settlements, and group PDF statements) with seamless switching and a **Vista globale (Global View)**.
  - Shared **Personal Overview** (`Area Personale`) aggregating net balances and mileage across all groups.
  - Users can be created **without an email** ("accounting-only") so passengers/drivers without portal access are still tracked accurately in cost splits, with color-coded dropdown/chip badges distinguishing same-group vs. cross-group members.
- **Multi-Segment & Retroactive Trips**:
  - Atomic vehicle locking (`AVAILABLE` / `IN_USE`) preventing concurrent double bookings.
  - Explicit manual **Driver** selection (never silently auto-assigned; editable afterward) and passenger chip selection.
  - Work/Personal slider toggle: **Work** (`WORK`) incurs zero personal charge; **Personal** (`PERSONAL`) splits fuel cost to the cent across occupants.
  - **"Tappa / Cambio passeggeri"** (Mid-trip Stop) splits an active trip cleanly across route/passenger/type changes; multi-segment retroactive trips catch forgotten drives.
- **Per-Vehicle Rental Contract Mileage Tracking**:
  - Optional `rental_start_date`, `rental_daily_km_limit`, and `rental_start_odometer` (auto-inferred from the first trip on/after the start date if omitted).
  - Real-time smart status chip on every vehicle card showing remaining km (`OK` green / `WARNING` amber at `>= 85%`) or contract overage (`EXCEEDED` red `+... km`).
- **Odometer Discrepancy Detection & Admin Reconstruction**:
  - Automatically flags missing odometer gaps, creates unattributed placeholder segments, and supports admin attribution/reconstruction or dismissal.
- **Dual Camera + Gallery Photo Capture**:
  - Every photo upload provides side-by-side **Camera** (`capture="environment"`) and **Gallery / File Library** (no `capture`, compatible with Android/Samsung One UI, iOS, and desktop) buttons, client-side WebP/JPEG compression (`<= 1200 px`), quick removal, private authenticated serving, and admin photo verification gallery (`PENDING` / `VERIFIED` / `FLAGGED`).
- **Full-to-Full Fuel Accounting Engine & Immutable Ledger**:
  - Calculates actual `Decimal` cost per km between consecutive full tank refuels (folding in partial top-ups), provisional estimates for open cycles, anomaly checks, deterministic cent-level split (`<= 1c` remainder distribution), append-only ledger with audited reversals, settlements, reimbursements, and common fund adjustments.
- **Installable PWA, Offline Outbox & Native Web Push Notifications**:
  - Service Worker asset caching, IndexedDB read cache, and idempotent offline queue (`X-Idempotency-Key`).
  - Zero-config **RFC 8291 (`aes128gcm`) + RFC 8292 (ES256 VAPID)** Web Push delivery via background workers with automatic VAPID keypair generation persisted in DB (`app_settings`), supporting Android PWAs, iOS 16.4+ Home Screen PWAs, and desktop browsers—even behind Cloudflare Access—plus optional Telegram alerts.
- **CSV / PDF Exports & Bank-Style Statements**:
  - Filtered CSV/PDF exports for trips, fuel cycles, accounting, admin logs, and per-user/per-group running-balance **Statement PDFs** via ReportLab.

---

## 2. User Guide

A complete end-user manual in Italian (Cloudflare OTP login, Android/iOS PWA installation, enabling Push Notifications, logging trips/refuels/photos, groups, rental chips, and offline mode) is available in:

- **[docs/GUIDA_UTENTE.md](docs/GUIDA_UTENTE.md)** *(and inside the app under **Area Personale → Guida Rapida all'Uso**)*

---

## 3. Architecture & Tech Stack

- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2, Pydantic 2, Alembic (`0001`–`0007`), SQLite in WAL mode (`BEGIN IMMEDIATE` for critical write transactions).
- **Push & Security**: `cryptography`, `PyJWT[crypto]`, `httpx` (pure RFC 8291/8292 Web Push with no extra third-party push dependency).
- **Frontend**: Jinja2 HTML templates, local CSS Liquid Glass design system, Alpine.js, Chart.js, Service Worker + IndexedDB (zero external runtime CDN dependencies).
- **Infrastructure**: Non-root Docker container exposed only locally (`8000`) and published securely via `cloudflared` (Cloudflare Tunnel + Cloudflare Access).

### Accounting Guarantees
1. **Deterministic cent splitting**: Dividing a cost across `N` occupants (`1 driver + passengers`) orders user IDs ascending and distributes any 1-cent remainder deterministically so segment totals always reconcile to the exact cent.
2. **Segments spanning a full refuel**: Segments crossing a `FULL` refuel odometer are split proportionally across their respective consolidated cycles; if either cycle is `ANOMALY`, the segment is flagged cleanly without fabricating costs.
3. **Work segments (`WORK`)**: Recorded with `user_id = NULL` (`WORK_CONSUMPTION`) and `reference_user_id = driver_id` to track organizational usage without creating personal credits or debts.

---

## 4. Requirements

- **Production**: Linux host with Docker Engine 24+ and Docker Compose v2 (or Arcane), plus a Cloudflare account with **Cloudflare Tunnel** (`cloudflared`) and **Cloudflare Zero Trust Access**.
- **Local Development / Testing**: Python 3.12+.

---

## 5. Installation & Configuration

### 5.1 Environment File
```bash
cp .env.example .env
```

Set at least the following required production variables in `.env`:
- `ENV=production`
- `SECRET_KEY` (strong 64+ character random string)
- `CF_ACCESS_TEAM_DOMAIN` (e.g., `yourteam.cloudflareaccess.com`)
- `CF_ACCESS_AUD` (Application Audience Tag from Cloudflare Zero Trust Access)
- Optional notifications:
  - `VAPID_SUBJECT` (e.g., `mailto:admin@yourdomain.com`; VAPID P-256 keys are generated and persisted automatically in SQLite if `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` are omitted)
  - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` for mirror alerts on Telegram

Production `.env` example:
```ini
ENV=production
APP_NAME=FleetBook
ORG_NAME=Your Organization
PROJECT_NAME=Fleet Management 2026
SECRET_KEY=replace-with-strong-64-char-random-secret
DATABASE_URL=sqlite:////data/fleet.db
DATA_DIR=/data
MEDIA_DIR=/media
TZ=Europe/Rome
CF_ACCESS_TEAM_DOMAIN=yourteam.cloudflareaccess.com
CF_ACCESS_AUD=a1b2c3d4e5f6...
VAPID_SUBJECT=mailto:admin@yourdomain.com
MAX_UPLOAD_SIZE=10485760
BACKUP_RETENTION_DAYS=30
FORGOTTEN_TRIP_HOURS=12
```

---

## 6. Deployment (Docker Compose / Ubuntu + Arcane)

For full **Ubuntu + Arcane** (`getarcane.app`) deployment with GitHub Actions CI publishing to **GitHub Container Registry (GHCR)** ([`.github/workflows/ci-publish.yml`](.github/workflows/ci-publish.yml) & [`compose.arcane.yaml`](compose.arcane.yaml)), see **[DEPLOY_ARCANE_UBUNTU.md](DEPLOY_ARCANE_UBUNTU.md)**.

For standard local Docker Compose builds:
```bash
mkdir -p data/backups media
docker compose up -d --build
```

Verify container health:
```bash
docker compose ps
curl -s http://127.0.0.1:8000/health
```

> **Security Note:** `docker-compose.yml` binds `127.0.0.1:8000` to localhost only so external requests cannot bypass Cloudflare Access. In `compose.arcane.yaml`, place the service on your private tunnel Docker network (e.g. `cloudflare_tunnels_default`).

---

## 7. Cloudflare Tunnel & Zero Trust Access Setup

1. **Cloudflare Tunnel (`cloudflared`)**: Create a Public Hostname (e.g., `fleetbook.yourdomain.com`) pointing `HTTP` traffic to `http://127.0.0.1:8000` (host mode) or `http://fleetbook:8000` (Docker network).
2. **Cloudflare Access**:
   - Navigate to **Zero Trust → Access → Applications → Self-hosted** and set the domain to `fleetbook.yourdomain.com`.
   - Attach an **Allow** policy listing authorized volunteer emails and enable **One-time PIN (Email OTP)**.
   - Copy the **AUD** tag into `CF_ACCESS_AUD` and your team domain into `CF_ACCESS_TEAM_DOMAIN`, then restart the container.

---

## 8. First-Run Onboarding

1. On first launch with an empty database, open your public URL and pass Cloudflare Access OTP.
2. FleetBook recognizes the verified email and presents **Initial System Setup**.
3. Enter the first Admin's full name, organization/project name, and initial vehicles with real starting odometers.
4. Once completed, `/api/onboarding/bootstrap` permanently locks (`409 Conflict`), and the admin manages users/groups from **Utenti & Audit**.

---

## 9. Backup, Restore & Database Migrations

### Online Backup & Verification
```bash
# Inside running container
docker compose exec fleetbook /app/backup/backup.sh

# Or directly on host
DATA_DIR=./data MEDIA_DIR=./media ./backup/backup.sh
```
Uses SQLite `.backup` (safe under WAL), runs `PRAGMA integrity_check`, archives `fleet.db`, `MEDIA_DIR`, and `.env` into `/data/backups/fleetbook_backup_YYYYMMDD_HHMMSS.tar.gz` with `.sha256` checksum and automatic retention cleanup (`BACKUP_RETENTION_DAYS`).

Daily cron example (`crontab -e`):
```cron
30 2 * * * cd /opt/stacks/fleetbook && docker compose exec -T fleetbook /app/backup/backup.sh >> /opt/stacks/fleetbook/data/backups/cron.log 2>&1
```

### Restore
```bash
docker compose stop fleetbook
DATA_DIR=./data MEDIA_DIR=./media ./backup/restore.sh ./data/backups/fleetbook_backup_YYYYMMDD_HHMMSS.tar.gz
docker compose start fleetbook
```

### Alembic Migrations
Container startup automatically runs `alembic upgrade head` (migrations `0001_initial_schema` through `0007_push_subscriptions`). To run locally:
```bash
alembic upgrade head
```

---

## 10. API Overview

- `GET /health`: Health & DB check.
- `GET /api/onboarding/status`, `POST /api/onboarding/bootstrap`: One-time initial admin & fleet setup.
- `GET /api/me`: Authenticated user profile and assigned group budgets.
- `GET /api/dashboard`: Live fleet state, personal KPIs, alerts, and admin global summary.
- `GET/POST /api/vehicles`, `PATCH/DELETE /api/vehicles/{id}`, `POST /api/vehicles/{id}/restore`, `POST /api/vehicles/{id}/documents`, `GET /api/vehicles/anomalies`: Fleet CRUD, documents, discrepancies, and rental mileage contract status (`rental_km`).
- `GET/POST /api/trips/start`, `POST /api/trips/retroactive`, `PATCH /api/trips/{id}`, `DELETE /api/trips/{id}`, `POST /api/trips/{id}/stop`, `POST /api/trips/{id}/end`, `POST /api/trips/{id}/cancel`, `POST /api/trips/{id}/force-close`, `POST /api/trips/anomalies/{id}/reconstruct`.
- `GET/POST /api/refuels`, `GET /api/refuels/cycles`, `POST /api/refuels/{id}/rectify`, `DELETE /api/refuels/{id}`.
- `GET /api/accounting/my-summary`, `GET /api/accounting/personal-overview`, `GET /api/accounting/group-summary`, `GET /api/accounting/ledger`, `POST /api/accounting/settlements`, `POST /api/accounting/reimbursements`, `POST /api/accounting/common-fund`.
- `GET/POST /api/budgets`, `PATCH/DELETE /api/budgets/{id}`, `POST /api/budgets/{id}/movements`: Group accounts and budgets.
- `GET/POST /api/issues`, `PATCH/DELETE /api/issues/{id}`: Vehicle maintenance issues.
- `GET /api/media`, `POST /api/media/upload`, `GET/DELETE /api/media/{id}`, `POST /api/media/{id}/review`.
- `GET /api/notifications`, `POST /api/notifications/read-all`, `POST /api/notifications/{id}/read`, `GET /api/notifications/push/config`, `POST /api/notifications/push/subscribe`, `POST /api/notifications/push/unsubscribe`, `POST /api/notifications/push/test`.
- `GET /api/reports/{kind}`, `GET /api/reports/{kind}/{csv|pdf}` (`trips`, `fuel`, `accounting`, `statement`, `admin`).
- `GET /api/admin/audit-logs`, `GET/PUT /api/admin/settings`, `POST /api/admin/check-forgotten`.

In `ENV=dev`, interactive OpenAPI docs are served at `/api/docs`.

---

## 11. Local Development & Testing

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pytest -v
```

Run the local dev server with a mock user (`ENV=dev` only):
```bash
ENV=dev MOCK_USER_EMAIL=admin@example.com DATABASE_URL=sqlite:///./data/fleet.db DATA_DIR=./data uvicorn app.main:app --reload
```

---

## 12. Troubleshooting

- **401 "Autenticazione Cloudflare Access richiesta"**: In production, direct requests without a valid `Cf-Access-Jwt-Assertion` header are rejected. Ensure requests enter through Cloudflare Access and verify `CF_ACCESS_AUD` / `CF_ACCESS_TEAM_DOMAIN`.
- **403 "Utente autenticato non censito"**: The user passed Cloudflare OTP, but their email is not yet linked to an active user in **Utenti & Audit**.
- **iOS PWA Notifications Not Appearing**: On iOS/iPadOS, Safari only permits Web Push after installing via **Share → Add to Home Screen** and launching from the Home Screen icon.
- **SQLite Lock Under Load**: Ensure `./data` resides on a local Linux filesystem (not NFS/SMB) so SQLite WAL mode works reliably.
