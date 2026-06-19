# LoadingPlanner AI

FastAPI application for generating operator-ready loading plans for paper rolls in containers, trailers, and wagons.

## What It Does

- Imports inventory from supported XLS/text formats.
- Generates deterministic loading plans with payload, dimensions, stacking, FIFO, and balance checks.
- Stores ready-to-ship plans for operator review.
- Lets operators complete loads using PIN-based operator sessions.
- Keeps completion history and reporting data.

## Local Setup

```powershell
.\.venv\Scripts\pip.exe install -r requirements.txt
$env:LP_BOOTSTRAP_ADMIN_PASSWORD = "change-this-local-password"
.\.venv\Scripts\uvicorn.exe app.main:app --reload --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/login`.

If an old local database contains the former `admin/admin123` account, the app disables that account unless `LP_ALLOW_INSECURE_DEFAULT_ADMIN=1` is set. For a real deployment, leave that variable unset or `0`.

## Production Configuration

Required:

- `LP_BOOTSTRAP_ADMIN_PASSWORD`: used only when no active admin exists.
- Persistent `LP_DB_PATH` storage, for example `/app/data/loading_planner.db`.
- HTTPS termination at the reverse proxy or hosting platform.

Recommended:

- Rotate the bootstrap password after first login by creating named admin/dispatcher accounts.
- Keep `LP_ALLOW_INSECURE_DEFAULT_ADMIN=0`.
- Back up the SQLite database file before imports and before application upgrades.
- Restrict access to the app by VPN, private network, or identity-aware proxy if used in a warehouse-only environment.

## Docker

```powershell
docker build -t loading-planner-ai .
docker run --rm -p 8000:8000 `
  -e LP_BOOTSTRAP_ADMIN_PASSWORD="replace-me" `
  -e LP_DB_PATH="/app/data/loading_planner.db" `
  -v loading-planner-data:/app/data `
  loading-planner-ai
```

## Security Changes

- Passwords use PBKDF2-SHA256 with per-password salts.
- Legacy SHA-256 password hashes are upgraded after successful login.
- The former default `admin/admin123` account is disabled by default.
- Operator PINs are hashed and no longer returned by the operators API.
- Operator loading uses short-lived session tokens instead of returning the PIN to the browser.
- Business endpoints now require authentication or an operator token.
- Generated plans and reservations are saved in one transaction.

## Verification

```powershell
.\.venv\Scripts\pytest.exe -q
```

## Automation

Backups, scheduled inventory imports, and validation jobs are documented in `AUTOMATION.md`.

## Compliance Boundary

The application checks configured loading constraints only. It does not certify legal compliance with Quebec, Canadian, transport, workplace safety, AAR, carrier, or customer-specific rules. A deployment owner must provide the actual company safety rules, privacy policy, retention policy, and incident process.
