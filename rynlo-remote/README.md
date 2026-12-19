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

## 30-Second Quick Test (No Tailscale or Rynlo Needed)

Want to try the dashboard and live streaming immediately on your laptop (or phone)?

**Windows:**
```bat
cd rynlo-remote
start.bat --demo
```

**macOS / Linux:**
```bash
cd rynlo-remote
python3 -m venv .venv && .venv/bin/pip install -r server/requirements.txt
.venv/bin/python -m server.main --demo
```

The terminal prints a **1-Click Login URL** (`http://127.0.0.1:8787/#pair=482917`) and a **6-digit Pairing Code** (`482-917`). Click the link or enter the 6-digit code — no `.env` editing, no copying 40-character tokens, and no Tailscale required to test.

To test from your **phone** right away without creating any account or installing a phone app, run Cloudflare's free Quick Tunnel in a second terminal:

```bash
cloudflared tunnel --url http://127.0.0.1:8787
```

Open the printed `https://*.trycloudflare.com` link on your phone and enter the 6-digit pairing code (or click **Pair Phone** in your laptop dashboard to copy a 1-tap login link).

---

## Step-by-Step Production Setup

### 1. Choose how your phone connects

By default, `BIND_HOST=auto` binds to your **Tailscale IP** when Tailscale is running and safely falls back to **`127.0.0.1`** otherwise (never `0.0.0.0` or public LAN).

| Option | Best for | Setup |
| --- | --- | --- |
| **Tailscale** *(recommended default)* | Permanent, private, zero-config encrypted access | Run `.\scripts\setup-tailscale.ps1` + install Tailscale app on phone |
| **Cloudflare Quick Tunnel** | Instant phone testing (no account, no phone app) | `cloudflared tunnel --url http://127.0.0.1:8787` |
| **Cloudflare Named Tunnel** | Permanent URL without any phone app | See [docs/connectivity.md](docs/connectivity.md) |

To set up **Tailscale** on Windows:

```powershell
cd rynlo-remote
powershell -ExecutionPolicy Bypass -File .\scripts\setup-tailscale.ps1
```

This installs Tailscale (if needed), signs you in, writes `BIND_HOST=tailscale` and a strong `RYNLO_REMOTE_TOKEN` to `.env`, and prints your private dashboard URL (e.g. `http://100.64.12.34:8787`).

### 2. Launch the sidecar

**Option 1 — One-command Windows launch (recommended):**

Double-click `start.bat` or run:

```bat
start.bat
```

On first run, `start.bat` creates `.venv`, installs dependencies, generates `.env` with a secure token (if missing), prints a **6-digit pairing code** and **1-Click Login link**, and binds only to Tailscale or `127.0.0.1`.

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

### 3. Pair your phone (Easy Login)

1. Open the dashboard URL on your phone (`http://<laptop-tailscale-ip>:8787` with Tailscale on, or your Cloudflare Tunnel `https://...` URL).
2. Enter the **6-digit pairing code** printed on your laptop — or click **Pair Phone** inside your laptop's dashboard to generate a fresh single-use 6-digit code / **1-Tap Login Link** (no need to type the long `RYNLO_REMOTE_TOKEN`, though it still works too).
3. Your browser receives an `HttpOnly` session cookie (valid 7 days) and connects to `/ws/events`.

### 4. Verify the live LLM stream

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
