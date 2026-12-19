# Connectivity Guide

Rynlo Remote never exposes your laptop directly to the public internet. Choose one of the two private tunnel options below.

| Feature | Option A: Tailscale (Default) | Option B: Cloudflare Tunnel |
| --- | --- | --- |
| Phone app required | Yes (Tailscale iOS / Android) | No (any mobile browser) |
| Public URL / DNS | None (private `100.x.y.z` WireGuard mesh) | HTTPS URL via Cloudflare edge |
| Encryption | End-to-end WireGuard | TLS to Cloudflare + outbound tunnel |
| Server `BIND_HOST` | `tailscale` (binds only to `100.x.y.z`) | `127.0.0.1` (loopback only) |
| Best for | Maximum privacy, zero config | Devices where you cannot install a VPN |

---

## Option A: Tailscale (Default, Recommended)

Tailscale creates a private, encrypted WireGuard network between your Windows laptop and your phone with no open router ports.

### 1. Laptop setup (Windows)
Run the helper script from `rynlo-remote\`:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup-tailscale.ps1
```

This script:
1. Installs Tailscale via `winget` if it is not installed.
2. Connects your laptop (`tailscale up`) and detects its private `100.x.y.z` Tailscale IP.
3. Configures `.env` with `BIND_HOST=tailscale` and generates a strong `RYNLO_REMOTE_TOKEN`.
4. Prints the exact dashboard URL (`http://100.x.y.z:8787`).

> **Optional HTTPS over Tailscale:** If you enable MagicDNS and HTTPS in your Tailscale admin console, you can run `tailscale serve --bg 8787` and set `RYNLO_REMOTE_SECURE_COOKIE=true` in `.env` for a `https://<laptop>.<tailnet>.ts.net` URL.

### 2. Phone setup
1. Install **Tailscale** from the Apple App Store or Google Play Store.
2. Sign in with the **same Tailscale account** used on your laptop.
3. Toggle Tailscale **On**.
4. Open `http://<laptop-tailscale-ip>:8787` in Safari or Chrome and enter your `RYNLO_REMOTE_TOKEN`.

---

## Option B: Cloudflare Tunnel (No App on Phone)

Cloudflare Tunnel opens an outbound encrypted connection from your laptop to Cloudflare's edge, so your phone only needs a regular web browser.

### Quick Tunnel (fastest test, temporary URL)
1. Start Rynlo Remote bound to loopback (`BIND_HOST=127.0.0.1`) via `start.bat`.
2. In a second PowerShell window, run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\setup-cloudflare-tunnel.ps1 -Quick
   ```
3. Open the `https://<random>.trycloudflare.com` URL printed by `cloudflared` on your phone and enter `RYNLO_REMOTE_TOKEN`.

### Persistent Named Tunnel (recommended for daily use)
1. In the [Cloudflare Zero Trust Dashboard](https://one.dash.cloudflare.com/), go to **Networks → Tunnels → Create a tunnel**.
2. Add a Public Hostname (e.g. `rynlo.yourdomain.com`) pointing to service `http://127.0.0.1:8787`.
3. Copy the tunnel token and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\setup-cloudflare-tunnel.ps1 -TunnelToken "<YOUR_TUNNEL_TOKEN>"
   ```
   (Or run via Docker: set `CLOUDFLARE_TUNNEL_TOKEN` in `.env` and run `docker compose --profile cloudflare up -d`.)
4. **Strongly recommended:** Add a **Cloudflare Access** policy (Email OTP / Google / GitHub) in front of `rynlo.yourdomain.com` for an extra layer of authentication before requests even reach your laptop.

---

## Security Rules

1. **Never expose Rynlo Remote directly on the public internet.** Do not forward port `8787` on your home router and do not bind to `0.0.0.0` on public or shared networks.
2. **Tunnel-interface-only binding is enforced by default.** `server/config.py` refuses to start if `BIND_HOST` is `0.0.0.0` or a public LAN IP unless `ALLOW_INSECURE_PUBLIC_BIND=true` is explicitly set.
3. **Keep `RYNLO_REMOTE_TOKEN` secret.** Rotate it anytime with:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\generate-token.ps1 -Force
   ```
   Rotating the token immediately invalidates all existing browser session cookies.
