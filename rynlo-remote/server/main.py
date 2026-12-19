"""FastAPI application and CLI entrypoint for Rynlo Remote."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .adapters import (
    AdapterControlError,
    AdapterControlUnsupportedError,
    BaseRynloAdapter,
    create_adapter,
)
from .auth import TokenAuthenticator, get_client_ip
from .config import Settings, detect_tailscale_ip, load_settings, resolve_bind_host
from .hub import EventHub
from .models import IngestEventRequest, LLMEvent, LoginRequest, RunStatus, StartRunRequest
from .store import RunStore

logger = logging.getLogger("rynlo_remote")

WEB_DIR = Path(__file__).resolve().parent / "web"


def create_app(
    settings: Settings | None = None,
    adapter_override: BaseRynloAdapter | None = None,
    resolved_host: str | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    bound_host = resolved_host or cfg.bind_host
    store = RunStore(cfg.db_path, max_history_runs=cfg.max_history_runs)
    hub = EventHub(store)
    auth = TokenAuthenticator(
        access_token=cfg.access_token,
        session_ttl_seconds=cfg.session_ttl_seconds,
        secure_cookie=cfg.secure_cookie,
    )
    adapter = adapter_override or create_adapter(cfg, hub.publish)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await adapter.start()
        try:
            yield
        finally:
            await adapter.stop()
            store.close()

    app = FastAPI(
        title="Rynlo Remote",
        description="Private sidecar API & mobile dashboard for observing and controlling Rynlo LLM runs.",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.store = store
    app.state.hub = hub
    app.state.auth = auth
    app.state.adapter = adapter

    def require_auth(request: Request) -> None:
        auth.require_request_auth(request)

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/auth/login")
    async def login(payload: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        client_ip = get_client_ip(request)
        if auth.rate_limiter.is_blocked(client_ip):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Try again in a few minutes.",
            )

        if not auth.verify_login_credential(payload.token):
            auth.rate_limiter.record_failure(client_ip)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid pairing code or access token",
            )

        auth.rate_limiter.reset(client_ip)
        auth.set_session_cookie(response)
        return {"authenticated": True}

    @app.post("/api/auth/pair-code", dependencies=[Depends(require_auth)])
    async def create_pair_code() -> dict[str, Any]:
        code, expires_in = auth.create_pairing_code(ttl_seconds=300)
        ts_ip = detect_tailscale_ip()
        return {
            "code": code,
            "formatted_code": f"{code[:3]}-{code[3:]}",
            "expires_in": expires_in,
            "bind_host": bound_host,
            "tailscale_ip": ts_ip,
            "port": cfg.port,
        }

    @app.post("/api/auth/logout")
    async def logout(response: Response) -> dict[str, bool]:
        auth.clear_session_cookie(response)
        return {"authenticated": False}

    @app.get("/api/auth/me")
    async def auth_me(request: Request) -> dict[str, bool]:
        return {"authenticated": auth.is_request_authenticated(request)}

    @app.get("/api/status", dependencies=[Depends(require_auth)])
    async def api_status() -> dict[str, Any]:
        active = store.get_active_runs()
        return {
            "status": "ok",
            "adapter": adapter.health(),
            "active_runs": len(active),
            "connected_clients": hub.client_count,
            "bind_host": bound_host,
            "port": cfg.port,
        }

    @app.get("/api/runs", dependencies=[Depends(require_auth)])
    async def list_runs(
        limit: int = Query(default=50, ge=1, le=200),
        run_status: RunStatus | None = Query(default=None, alias="status"),
    ) -> dict[str, Any]:
        runs = store.list_runs(limit=limit, status=run_status)
        return {"runs": [r.model_dump() for r in runs]}

    @app.get("/api/runs/{run_id}", dependencies=[Depends(require_auth)])
    async def get_run(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")
        events = store.get_run_events(run_id)
        return {
            "run": run.model_dump(),
            "events": [e.model_dump() for e in events],
        }

    @app.delete("/api/runs", dependencies=[Depends(require_auth)])
    async def clear_runs() -> dict[str, int]:
        deleted = store.clear_completed()
        await hub.broadcast({"type": "history_cleared", "deleted": deleted})
        return {"deleted": deleted}

    @app.post("/api/runs/start", dependencies=[Depends(require_auth)])
    async def start_run(payload: StartRunRequest) -> dict[str, Any]:
        try:
            run_id = await adapter.start_run(
                prompt=payload.prompt,
                model=payload.model,
                metadata=payload.metadata,
            )
        except AdapterControlUnsupportedError as exc:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
        except AdapterControlError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return {"run_id": run_id, "status": "started"}

    @app.post("/api/runs/{run_id}/stop", dependencies=[Depends(require_auth)])
    async def stop_run(run_id: str) -> dict[str, Any]:
        try:
            ok = await adapter.stop_run(run_id)
        except AdapterControlUnsupportedError as exc:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
        except AdapterControlError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return {"run_id": run_id, "stopped": ok}

    @app.post("/api/runs/{run_id}/cancel", dependencies=[Depends(require_auth)])
    async def cancel_run(run_id: str) -> dict[str, Any]:
        try:
            ok = await adapter.cancel_run(run_id)
        except AdapterControlUnsupportedError as exc:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
        except AdapterControlError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return {"run_id": run_id, "cancelled": ok}

    @app.post("/api/events", dependencies=[Depends(require_auth)])
    async def ingest_event(payload: IngestEventRequest) -> dict[str, Any]:
        event = LLMEvent(
            run_id=payload.run_id,
            event_type=payload.event_type,
            model=payload.model,
            prompt=payload.prompt,
            token=payload.token,
            output=payload.output,
            error=payload.error,
            metadata=payload.metadata,
            source=payload.source,
        )
        run = await hub.publish(event)
        return {"event": event.model_dump(), "run": run.model_dump()}

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket) -> None:
        ok, expires_at = auth.authenticate_websocket(websocket)
        if not ok:
            await websocket.close(code=4401, reason="Unauthorized")
            return

        await hub.connect(websocket, expires_at=expires_at)
        try:
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "adapter": adapter.health(),
                    "active_runs": [r.model_dump() for r in store.get_active_runs()],
                    "runs": [r.model_dump() for r in store.list_runs(limit=50)],
                }
            )
            while True:
                if expires_at is not None:
                    remaining = expires_at - time.time()
                    if remaining <= 0:
                        await websocket.close(code=4401, reason="Session expired")
                        break
                    try:
                        msg = await asyncio.wait_for(websocket.receive_text(), timeout=remaining)
                    except asyncio.TimeoutError:
                        await websocket.close(code=4401, reason="Session expired")
                        break
                else:
                    msg = await websocket.receive_text()

                if msg.strip().lower() == "ping":
                    await websocket.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            await hub.disconnect(websocket)

    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Rynlo Remote sidecar server")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Quick-test mode: mock LLM adapter, auto bind (Tailscale or 127.0.0.1), ephemeral token if unset.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.demo:
        os.environ.setdefault("RYNLO_ADAPTER", "mock")
        os.environ.setdefault("BIND_HOST", "127.0.0.1")
        os.environ.setdefault("RYNLO_REMOTE_DB_PATH", ":memory:")
        if not os.getenv("RYNLO_REMOTE_TOKEN"):
            os.environ["RYNLO_REMOTE_TOKEN"] = secrets.token_urlsafe(32)

    try:
        settings = load_settings()
        host = resolve_bind_host(
            settings.bind_host,
            allow_insecure_public_bind=settings.allow_insecure_public_bind,
        )
    except ValueError as exc:
        logger.error("Startup aborted: %s", exc)
        sys.exit(1)

    if settings.allow_insecure_public_bind and host in {"0.0.0.0", "::"}:
        logger.warning(
            "SECURITY WARNING: Binding to %s because ALLOW_INSECURE_PUBLIC_BIND=true. "
            "Do not expose Rynlo Remote directly to the public internet.",
            host,
        )

    app = create_app(settings=settings, resolved_host=host)
    pair_code, pair_ttl = app.state.auth.create_pairing_code(ttl_seconds=600)
    formatted_code = f"{pair_code[:3]}-{pair_code[3:]}"
    url_host = f"[{host}]" if ":" in host else host
    base_url = f"http://{url_host}:{settings.port}"
    is_local_only = host in {"127.0.0.1", "::1"}

    print(
        "\n============================================================\n"
        f"  Rynlo Remote is ready!  (adapter: {settings.adapter_mode})\n"
        f"  Dashboard URL : {base_url}\n"
        f"  1-Click Login : {base_url}/#pair={pair_code}\n"
        f"  Pairing Code  : {formatted_code}  (single-use, valid {pair_ttl // 60} min)\n"
        + (
            "  Connection    : Local only (127.0.0.1)\n"
            f"  Phone Access  : cloudflared tunnel --url {base_url}\n"
            "                  or install Tailscale for private access.\n"
            if is_local_only
            else f"  Connection    : Tailscale private tunnel ({host})\n"
            "  Phone Access  : Open the Dashboard URL on your phone with Tailscale on.\n"
        )
        + "============================================================\n",
        flush=True,
    )
    uvicorn.run(app, host=host, port=settings.port, log_level="info")


if __name__ == "__main__":
    main()
