# Rynlo Remote

Standalone sidecar service and mobile-first dashboard for observing and controlling a Windows laptop running **Rynlo** from your phone over long distance — without modifying the installed Rynlo app.

## What's Included

- **`server/`** — FastAPI REST + WebSocket sidecar streaming LLM events (`request_received`, `model_running`, `token`, `completed`, `error`, `stopped`, `cancelled`) with SQLite history and shared-token auth.
- **`server/adapters/rynlo.py`** — Pluggable capture adapter interface (`BaseRynloAdapter`) with:
  - `log_tail` *(default)*: tails Rynlo log files (JSONL or plain text) with rotation handling.
  - `local_api`: connects to a local Rynlo HTTP/SSE API on `127.0.0.1` if exposed.
  - `mock`: built-in token-streaming simulator for verifying your phone connection.
- **`server/web/`** — Mobile-first web dashboard with live streaming output, run history, filters, and Start / Stop / Cancel controls.
- **`scripts/`** — Windows setup scripts for **Tailscale** *(default)* and **Cloudflare Tunnel**.
- **`start.bat` & `docker-compose.yml`** — One-command launch options.

---

## Step-by-Step Setup

### 1. Install on your Windows laptop

Prerequisites: **Python 3.10+** (checked with `python --version`) and Rynlo installed on the laptop.

Clone or download this folder (`rynlo-remote/`), then run the default **Tailscale** setup script in PowerShell:

```powershell
cd rynlo-remote
powershell -ExecutionPolicy Bypass -File .\scripts\setup-tailscale.ps1
```

This installs Tailscale (if needed), signs you in, writes `BIND_HOST=tailscale` and a strong `RYNLO_REMOTE_TOKEN` to `.env`, and prints your private dashboard URL (e.g. `http://100.64.12.34:8787`).

*(Prefer not to install an app on your phone? See [docs/connectivity.md](docs/connectivity.md) for **Option B: Cloudflare Tunnel**.)*

### 2. Launch the sidecar

**Option 1 — One-command Windows launch (recommended):**

Double-click `start.bat` or run in Command Prompt / PowerShell:

```bat
start.bat
```

On first run, `start.bat` creates `.venv`, installs dependencies, generates `.env` with a secure token (if missing), and binds the server strictly to your Tailscale interface.

**Option 2 — Docker Compose:**

```powershell
# Copy .env.example -> .env, set RYNLO_REMOTE_TOKEN and DOCKER_BIND_IP=<tailscale-ip>
docker compose up -d --build
```

For Cloudflare Tunnel via Docker:

```powershell
# Set CLOUDFLARE_TUNNEL_TOKEN in .env (DOCKER_BIND_IP stays 127.0.0.1)
docker compose --profile cloudflare up -d --build
```

### 3. Pair your phone

1. Install **Tailscale** on your phone (iOS App Store / Android Play Store) and sign in with the **same account** as your laptop.
2. Turn Tailscale **On** (works over 5G / LTE / any remote Wi-Fi).
3. Copy your `RYNLO_REMOTE_TOKEN` from `rynlo-remote\.env`.

### 4. Open the dashboard URL

Open `http://<laptop-tailscale-ip>:8787` in your phone's browser, paste your `RYNLO_REMOTE_TOKEN`, and tap **Connect**. Your browser receives an `HttpOnly` session cookie and connects to the live WebSocket stream (`/ws/events`).

### 5. Verify the live LLM stream

You can verify end-to-end streaming in either of two ways:

- **Built-in simulator:** Set `RYNLO_ADAPTER=mock` in `.env`, restart `start.bat`, then tap **Start Run** on your phone. You should see tokens stream live in **Live Operation**, test **Stop** / **Cancel** mid-stream, and see the run appear in **History**. Switch back to `RYNLO_ADAPTER=log_tail` afterward.
- **Live webhook test (while running `log_tail`):** Send a test event from your laptop:
  ```powershell
  $token = (Select-String -Path .env -Pattern '^RYNLO_REMOTE_TOKEN=(.+)$').Matches[0].Groups[1].Value
  Invoke-RestMethod -Method Post -Uri "http://100.x.y.z:8787/api/events" `
    -Headers @{ Authorization = "Bearer $token" } `
    -ContentType "application/json" `
    -Body '{"run_id":"test_1","event_type":"token","model":"rynlo-local","token":"Hello from Rynlo!"}'
  ```

---

## Configuring & Swapping the Rynlo Adapter

All Rynlo integration lives in `server/adapters/rynlo.py` behind `BaseRynloAdapter`:

| `RYNLO_ADAPTER` | How it captures Rynlo | Configuration |
| --- | --- | --- |
| `log_tail` *(default)* | Tails Rynlo `.log` / `.jsonl` files (handles rotation) | `RYNLO_LOG_PATH` (defaults to `%APPDATA%\Rynlo\logs`), optional `RYNLO_CONTROL_START_CMD` / `RYNLO_CONTROL_STOP_CMD` |
| `local_api` | Subscribes to local Rynlo HTTP/SSE API (`/events`, `/api/runs`) | `RYNLO_LOCAL_API_URL` (default `http://127.0.0.1:11435`), `RYNLO_LOCAL_API_KEY` |
| `mock` | Local token-streaming simulator | None |

To add a custom capture mechanism later, subclass `BaseRynloAdapter` in `server/adapters/rynlo.py` and register it in `create_adapter()`.

---

## API Reference

All `/api/*` endpoints (except `/api/health` and `/api/auth/login`) require either the session cookie or `Authorization: Bearer <RYNLO_REMOTE_TOKEN>`.

- `GET /api/health` — Liveness probe
- `POST /api/auth/login` — Exchange shared token for `HttpOnly` session cookie
- `GET /api/status` — Adapter health, active runs, connected WebSocket clients
- `GET /api/runs` — List run history (`?status=running&limit=50`)
- `GET /api/runs/{run_id}` — Run details + full event timeline
- `POST /api/runs/start` — Start a new run (`{ "prompt": "...", "model": "..." }`)
- `POST /api/runs/{run_id}/stop` — Gracefully stop an active run
- `POST /api/runs/{run_id}/cancel` — Immediately cancel an active run
- `POST /api/events` — Ingest an `LLMEvent` from an external script/hook
- `WS /ws/events` — Real-time event stream (`snapshot` + live `event` frames)

---

## Security Notes

- **Do not expose Rynlo Remote directly on the public internet.** Never port-forward port `8787` on your router or bind to `0.0.0.0` on untrusted networks.
- The server **refuses to bind to non-tunnel interfaces** (such as `0.0.0.0` or LAN IPs) unless `ALLOW_INSECURE_PUBLIC_BIND=true` is explicitly set.
- Failed login attempts are rate-limited per IP, tokens are verified in constant time, and session cookies are `HttpOnly` + HMAC-signed with your token.
