"""Configuration and tunnel-interface-only bind validation for Rynlo Remote."""

from __future__ import annotations

import ipaddress
import os
import platform
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")

DISALLOWED_PLACEHOLDER_TOKENS = {
    "",
    "change_me",
    "changeme",
    "replace_me",
    "your-secret-token",
    "your_access_token_here",
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def is_allowed_tunnel_ip(host: str) -> bool:
    """Return True if host is loopback or a Tailscale tunnel IP."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False

    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in TAILSCALE_IPV4_NET:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip in TAILSCALE_IPV6_NET:
        return True
    return False


def detect_tailscale_ip(allow_hostname_fallback: bool = True) -> str | None:
    """Detect the local machine's Tailscale IPv4 address (100.64.0.0/10)."""
    candidates = []
    ts_bin = shutil.which("tailscale")
    if ts_bin:
        candidates.append(ts_bin)
    if platform.system() == "Windows":
        candidates.extend(
            [
                r"C:\Program Files\Tailscale\tailscale.exe",
                r"C:\Program Files (x86)\Tailscale\tailscale.exe",
            ]
        )

    for binary in candidates:
        if not os.path.exists(binary):
            continue
        try:
            proc = subprocess.run(
                [binary, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    ip_str = line.strip()
                    if is_allowed_tunnel_ip(ip_str) and not ipaddress.ip_address(ip_str).is_loopback:
                        return ip_str
        except OSError:
            continue

    if not allow_hostname_fallback:
        return None

    # Fallback: check local hostname addresses for a 100.64.0.0/10 interface
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip_str = info[4][0]
            if is_allowed_tunnel_ip(ip_str) and not ipaddress.ip_address(ip_str).is_loopback:
                return ip_str
    except OSError:
        pass

    return None


def resolve_bind_host(bind_host: str, allow_insecure_public_bind: bool = False) -> str:
    """Resolve BIND_HOST and enforce binding to tunnel or loopback interfaces only."""
    host = bind_host.strip()
    if host.lower() == "localhost":
        return "127.0.0.1"

    if host.lower() == "auto":
        ts_ip = detect_tailscale_ip(allow_hostname_fallback=False)
        return ts_ip or "127.0.0.1"

    if host.lower() == "tailscale":
        ts_ip = detect_tailscale_ip()
        if not ts_ip:
            raise ValueError(
                "BIND_HOST=tailscale could not detect a Tailscale IPv4 address (100.64.0.0/10). "
                "Start Tailscale (see scripts/setup-tailscale.ps1), or set BIND_HOST=auto / 127.0.0.1."
            )
        return ts_ip

    if is_allowed_tunnel_ip(host):
        return host

    if allow_insecure_public_bind:
        return host

    raise ValueError(
        f"Refusing to bind to '{host}': Rynlo Remote only binds to the Tailscale tunnel "
        "interface (100.64.0.0/10) or loopback (127.0.0.1 / ::1) by default. "
        "Do NOT expose this service directly on the public internet. "
        "Use BIND_HOST=auto, BIND_HOST=tailscale, or BIND_HOST=127.0.0.1 (with Cloudflare Tunnel), "
        "or explicitly set ALLOW_INSECURE_PUBLIC_BIND=true if you understand the risk."
    )


def default_rynlo_log_path() -> str:
    """Return a sensible default Rynlo log path on Windows or fallback path elsewhere."""
    if platform.system() == "Windows":
        appdata = os.getenv("APPDATA", "")
        localappdata = os.getenv("LOCALAPPDATA", "")
        for base in (appdata, localappdata):
            if base:
                candidate = Path(base) / "Rynlo" / "logs"
                if candidate.exists():
                    return str(candidate)
        if appdata:
            return str(Path(appdata) / "Rynlo" / "logs")
    return str(Path(__file__).resolve().parent.parent / "data" / "rynlo.log")


@dataclass(frozen=True)
class Settings:
    access_token: str
    bind_host: str = "auto"
    port: int = 8787
    allow_insecure_public_bind: bool = False
    adapter_mode: str = "log_tail"
    rynlo_log_path: str = ""
    rynlo_local_api_url: str = "http://127.0.0.1:11435"
    rynlo_local_api_key: str = ""
    rynlo_control_start_cmd: str = ""
    rynlo_control_stop_cmd: str = ""
    db_path: str = ""
    max_history_runs: int = 200
    session_ttl_seconds: int = 60 * 60 * 24 * 7
    secure_cookie: bool = False
    poll_interval_seconds: float = 0.5

    def validate(self) -> None:
        if self.access_token.strip().lower() in DISALLOWED_PLACEHOLDER_TOKENS:
            raise ValueError(
                "RYNLO_REMOTE_TOKEN must be set to a strong, non-placeholder secret token. "
                "Generate one with scripts/generate-token.ps1 or `python -c \"import secrets; print(secrets.token_urlsafe(32))\"`."
            )
        if len(self.access_token.strip()) < 16:
            raise ValueError("RYNLO_REMOTE_TOKEN must be at least 16 characters long.")
        if self.adapter_mode not in {"log_tail", "local_api", "mock"}:
            raise ValueError(
                f"Invalid RYNLO_ADAPTER='{self.adapter_mode}'. Expected one of: log_tail, local_api, mock."
            )
        if not (1 <= self.port <= 65535):
            raise ValueError(f"Invalid RYNLO_REMOTE_PORT={self.port}.")


def load_settings(env_file: str | Path | None = None) -> Settings:
    """Load Settings from environment variables (and optional .env file)."""
    if env_file is None:
        env_path = os.getenv("RYNLO_REMOTE_ENV_FILE")
        if env_path:
            load_dotenv(env_path, override=False)
        else:
            default_env = Path(__file__).resolve().parent.parent / ".env"
            if default_env.exists():
                load_dotenv(default_env, override=False)
    else:
        load_dotenv(env_file, override=False)

    root_dir = Path(__file__).resolve().parent.parent
    default_db = str(root_dir / "data" / "rynlo_remote.db")

    settings = Settings(
        access_token=os.getenv("RYNLO_REMOTE_TOKEN", "").strip(),
        bind_host=os.getenv("BIND_HOST", "auto").strip(),
        port=int(os.getenv("RYNLO_REMOTE_PORT", "8787")),
        allow_insecure_public_bind=_env_bool("ALLOW_INSECURE_PUBLIC_BIND", False),
        adapter_mode=os.getenv("RYNLO_ADAPTER", "log_tail").strip().lower(),
        rynlo_log_path=os.getenv("RYNLO_LOG_PATH", "").strip() or default_rynlo_log_path(),
        rynlo_local_api_url=os.getenv("RYNLO_LOCAL_API_URL", "http://127.0.0.1:11435").strip(),
        rynlo_local_api_key=os.getenv("RYNLO_LOCAL_API_KEY", "").strip(),
        rynlo_control_start_cmd=os.getenv("RYNLO_CONTROL_START_CMD", "").strip(),
        rynlo_control_stop_cmd=os.getenv("RYNLO_CONTROL_STOP_CMD", "").strip(),
        db_path=os.getenv("RYNLO_REMOTE_DB_PATH", "").strip() or default_db,
        max_history_runs=int(os.getenv("RYNLO_REMOTE_MAX_HISTORY", "200")),
        session_ttl_seconds=int(os.getenv("RYNLO_REMOTE_SESSION_TTL", str(60 * 60 * 24 * 7))),
        secure_cookie=_env_bool("RYNLO_REMOTE_SECURE_COOKIE", False),
        poll_interval_seconds=float(os.getenv("RYNLO_POLL_INTERVAL", "0.5")),
    )
    settings.validate()
    return settings
