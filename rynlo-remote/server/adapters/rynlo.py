"""Pluggable Rynlo activity capture adapters.

Swap capture strategies by implementing `BaseRynloAdapter` or selecting via `RYNLO_ADAPTER`:
  - `log_tail`  (default): tails Rynlo log files (JSONL or plain-text logs)
  - `local_api` : connects to a local Rynlo HTTP/SSE API on 127.0.0.1
  - `mock`      : simulates token-by-token LLM runs for setup verification & demos
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..models import EventType, LLMEvent, new_id

logger = logging.getLogger("rynlo_remote.adapter")

EventEmitter = Callable[[LLMEvent], Awaitable[Any]]


class AdapterControlUnsupportedError(RuntimeError):
    """Raised when the active adapter has no control hook configured for an action."""


class AdapterControlError(RuntimeError):
    """Raised when forwarding a run control action to Rynlo fails."""

_JSON_EVENT_MAP: dict[str, EventType] = {
    "request_received": EventType.REQUEST_RECEIVED,
    "request": EventType.REQUEST_RECEIVED,
    "prompt": EventType.REQUEST_RECEIVED,
    "start": EventType.REQUEST_RECEIVED,
    "model_running": EventType.MODEL_RUNNING,
    "running": EventType.MODEL_RUNNING,
    "generating": EventType.MODEL_RUNNING,
    "inference_start": EventType.MODEL_RUNNING,
    "token": EventType.TOKEN,
    "delta": EventType.TOKEN,
    "chunk": EventType.TOKEN,
    "output": EventType.TOKEN,
    "completed": EventType.COMPLETED,
    "complete": EventType.COMPLETED,
    "done": EventType.COMPLETED,
    "finished": EventType.COMPLETED,
    "error": EventType.ERROR,
    "failed": EventType.ERROR,
    "stopped": EventType.STOPPED,
    "cancelled": EventType.CANCELLED,
    "canceled": EventType.CANCELLED,
    "status": EventType.STATUS,
}

_KV_RE = re.compile(r'(\b[a-zA-Z_][a-zA-Z0-9_]*)=("([^"]*)"|\'([^\']*)\'|(\S+))')


def _extract_kv(line: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for match in _KV_RE.finditer(line):
        key = match.group(1).lower()
        value = match.group(3) or match.group(4) or match.group(5) or ""
        result[key] = value
    return result


def parse_log_line(line: str, active_run_id: str | None = None) -> LLMEvent | None:
    """Parse a single JSONL or plain-text Rynlo log line into an LLMEvent."""
    stripped = line.strip()
    if not stripped:
        return None

    # 1. Structured JSONL format
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None

        if isinstance(data, dict):
            raw_type = str(
                data.get("event_type")
                or data.get("event")
                or data.get("type")
                or ""
            ).strip().lower()
            event_type = _JSON_EVENT_MAP.get(raw_type)
            if event_type is None:
                if "error" in data and data["error"]:
                    event_type = EventType.ERROR
                elif "token" in data or "delta" in data:
                    event_type = EventType.TOKEN
                else:
                    return None

            run_id = str(
                data.get("run_id")
                or data.get("request_id")
                or data.get("id")
                or active_run_id
                or new_id("run")
            )
            token_val = data.get("token")
            if token_val is None and event_type == EventType.TOKEN:
                token_val = data.get("delta") or data.get("text")

            kwargs: dict[str, Any] = {
                "run_id": run_id,
                "event_type": event_type,
                "model": data.get("model"),
                "prompt": data.get("prompt"),
                "token": str(token_val) if token_val is not None else None,
                "output": data.get("output"),
                "error": str(data["error"]) if data.get("error") else None,
                "metadata": data.get("metadata") if isinstance(data.get("metadata"), dict) else {},
                "source": "log_tail",
            }
            if data.get("timestamp"):
                kwargs["timestamp"] = str(data["timestamp"])
            return LLMEvent(**kwargs)

    # 2. Plain-text heuristic log parsing
    lower = stripped.lower()
    kv = _extract_kv(stripped)
    run_id = kv.get("run_id") or kv.get("request_id") or active_run_id or new_id("run")
    model = kv.get("model")

    if any(marker in lower for marker in ("request_received", "request received", "prompt received")):
        return LLMEvent(
            run_id=run_id,
            event_type=EventType.REQUEST_RECEIVED,
            model=model,
            prompt=kv.get("prompt"),
            metadata={"raw": stripped},
            source="log_tail",
        )

    if any(marker in lower for marker in ("model_running", "model running", "inference started", "generating")):
        return LLMEvent(
            run_id=run_id,
            event_type=EventType.MODEL_RUNNING,
            model=model,
            metadata={"raw": stripped},
            source="log_tail",
        )

    if "token=" in lower or "[token]" in lower:
        token_text = kv.get("token")
        if token_text is None and "[token]" in lower:
            idx = lower.index("[token]") + len("[token]")
            token_text = stripped[idx:].lstrip(" :")
        return LLMEvent(
            run_id=run_id,
            event_type=EventType.TOKEN,
            model=model,
            token=token_text or "",
            source="log_tail",
        )

    if any(marker in lower for marker in ("completed", "inference finished", "generation done")):
        return LLMEvent(
            run_id=run_id,
            event_type=EventType.COMPLETED,
            model=model,
            output=kv.get("output"),
            metadata={"raw": stripped},
            source="log_tail",
        )

    if any(marker in lower for marker in ("cancelled", "canceled")):
        return LLMEvent(
            run_id=run_id,
            event_type=EventType.CANCELLED,
            model=model,
            metadata={"raw": stripped},
            source="log_tail",
        )

    if any(marker in lower for marker in ("error", "exception", "traceback", "failed")):
        return LLMEvent(
            run_id=run_id,
            event_type=EventType.ERROR,
            model=model,
            error=kv.get("error") or stripped,
            source="log_tail",
        )

    return None


class BaseRynloAdapter(ABC):
    """Abstract interface for capturing Rynlo LLM events and forwarding run controls."""

    name: str = "base"

    def __init__(self, settings: Settings, emit: EventEmitter) -> None:
        self.settings = settings
        self.emit = emit

    @abstractmethod
    async def start(self) -> None:
        """Start background monitoring/streaming."""

    @abstractmethod
    async def stop(self) -> None:
        """Cleanly stop background tasks and release resources."""

    @abstractmethod
    async def start_run(
        self,
        prompt: str = "",
        model: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Trigger a new LLM run and return its run_id."""

    @abstractmethod
    async def stop_run(self, run_id: str) -> bool:
        """Gracefully stop an active run."""

    @abstractmethod
    async def cancel_run(self, run_id: str) -> bool:
        """Immediately cancel an active run."""

    @abstractmethod
    def health(self) -> dict[str, Any]:
        """Return adapter status metadata for the dashboard."""


class LogTailAdapter(BaseRynloAdapter):
    """Tails a Rynlo log file or log directory and parses LLM events in real time."""

    name = "log_tail"

    def __init__(self, settings: Settings, emit: EventEmitter) -> None:
        super().__init__(settings, emit)
        self._target = Path(settings.rynlo_log_path)
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._current_file: Path | None = None
        self._current_file_id: tuple[int, int] | None = None
        self._initialized: bool = False
        self._offset: int = 0
        self._partial_bytes: bytes = b""
        self._active_run_id: str | None = None
        self._lines_read: int = 0
        self._events_emitted: int = 0
        self._processes: dict[str, asyncio.subprocess.Process] = {}

    def _resolve_log_file(self) -> Path | None:
        if self._target.is_file():
            return self._target
        if self._target.is_dir():
            candidates = sorted(
                (
                    p
                    for p in self._target.iterdir()
                    if p.is_file() and p.suffix.lower() in {".log", ".jsonl", ".txt"}
                ),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            return candidates[0] if candidates else None
        return None

    async def start(self) -> None:
        self._stop_event.clear()
        self._task = asyncio.create_task(self._tail_loop(), name="rynlo-log-tail")
        logger.info("LogTailAdapter started watching %s", self._target)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for run_id, proc in list(self._processes.items()):
            if proc.returncode is None:
                proc.terminate()
            await self.emit(LLMEvent(run_id=run_id, event_type=EventType.STOPPED, source=self.name))
        self._processes.clear()

    async def _tail_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                log_file = self._resolve_log_file()
                if log_file is None or not log_file.exists():
                    self._current_file = None
                    self._current_file_id = None
                    self._initialized = True
                    self._partial_bytes = b""
                    await asyncio.sleep(self.settings.poll_interval_seconds)
                    continue

                st = log_file.stat()
                file_id = (st.st_dev, st.st_ino)
                if self._current_file != log_file:
                    same_inode = self._current_file_id is not None and file_id == self._current_file_id
                    self._current_file = log_file
                    self._current_file_id = file_id
                    if not same_inode:
                        self._partial_bytes = b""
                        if not self._initialized:
                            # Start at EOF for pre-existing logs on initial boot
                            self._offset = st.st_size
                            self._initialized = True
                        else:
                            # Read newly created or rotated log files from byte 0
                            self._offset = 0

                size = st.st_size
                if size < self._offset:
                    # Log was truncated in place
                    self._offset = 0
                    self._partial_bytes = b""

                if size > self._offset:
                    with log_file.open("rb") as fh:
                        fh.seek(self._offset)
                        chunk = fh.read()
                        self._offset = fh.tell()

                    buf = self._partial_bytes + chunk
                    last_nl = buf.rfind(b"\n")
                    if last_nl == -1:
                        self._partial_bytes = buf
                    else:
                        complete = buf[:last_nl].decode("utf-8", errors="replace")
                        self._partial_bytes = buf[last_nl + 1 :]
                        for line in complete.splitlines():
                            self._lines_read += 1
                            event = parse_log_line(line, active_run_id=self._active_run_id)
                            if event is not None:
                                self._active_run_id = event.run_id
                                if event.event_type in {
                                    EventType.COMPLETED,
                                    EventType.STOPPED,
                                    EventType.CANCELLED,
                                    EventType.ERROR,
                                }:
                                    self._active_run_id = None
                                self._events_emitted += 1
                                await self.emit(event)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("LogTailAdapter poll error: %s", exc)

            await asyncio.sleep(self.settings.poll_interval_seconds)

    async def start_run(
        self,
        prompt: str = "",
        model: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        if not self.settings.rynlo_control_start_cmd:
            raise AdapterControlUnsupportedError(
                "Start Run is not configured for log_tail mode. Set RYNLO_CONTROL_START_CMD, "
                "switch to RYNLO_ADAPTER=local_api, or use RYNLO_ADAPTER=mock to simulate runs."
            )

        run_id = new_id("run")
        env = os.environ.copy()
        env["RYNLO_RUN_ID"] = run_id
        env["RYNLO_PROMPT"] = prompt
        if model:
            env["RYNLO_MODEL"] = model
        prev_run_id = self._active_run_id
        self._active_run_id = run_id
        try:
            proc = await asyncio.create_subprocess_shell(
                self.settings.rynlo_control_start_cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            self._active_run_id = prev_run_id
            raise
        self._processes[run_id] = proc
        await self.emit(
            LLMEvent(
                run_id=run_id,
                event_type=EventType.REQUEST_RECEIVED,
                model=model,
                prompt=prompt,
                metadata=metadata or {},
                source=self.name,
            )
        )
        await self.emit(
            LLMEvent(
                run_id=run_id,
                event_type=EventType.MODEL_RUNNING,
                model=model,
                source=self.name,
            )
        )
        return run_id

    async def _terminate_run(self, run_id: str, event_type: EventType) -> bool:
        proc = self._processes.pop(run_id, None)
        has_live_proc = proc is not None and proc.returncode is None
        if not has_live_proc and not self.settings.rynlo_control_stop_cmd:
            raise AdapterControlUnsupportedError(
                f"{event_type.value.capitalize()} is not configured for log_tail mode without "
                "RYNLO_CONTROL_STOP_CMD or a managed run subprocess."
            )

        if has_live_proc and proc is not None:
            if event_type == EventType.CANCELLED:
                proc.kill()
            else:
                proc.terminate()

        if self.settings.rynlo_control_stop_cmd:
            env = os.environ.copy()
            env["RYNLO_RUN_ID"] = run_id
            env["RYNLO_STOP_REASON"] = event_type.value
            stop_proc = await asyncio.create_subprocess_shell(
                self.settings.rynlo_control_stop_cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            rc = await stop_proc.wait()
            if rc != 0:
                if has_live_proc:
                    logger.warning(
                        "RYNLO_CONTROL_STOP_CMD exited with code %d after terminating managed run %s",
                        rc,
                        run_id,
                    )
                else:
                    raise AdapterControlError(
                        f"RYNLO_CONTROL_STOP_CMD exited with code {rc} for run {run_id}."
                    )

        if self._active_run_id == run_id:
            self._active_run_id = None

        await self.emit(
            LLMEvent(
                run_id=run_id,
                event_type=event_type,
                source=self.name,
            )
        )
        return True

    async def stop_run(self, run_id: str) -> bool:
        return await self._terminate_run(run_id, EventType.STOPPED)

    async def cancel_run(self, run_id: str) -> bool:
        return await self._terminate_run(run_id, EventType.CANCELLED)

    def health(self) -> dict[str, Any]:
        return {
            "adapter": self.name,
            "target_path": str(self._target),
            "active_file": str(self._current_file) if self._current_file else None,
            "status": "watching" if self._current_file else "waiting_for_log_file",
            "lines_read": self._lines_read,
            "events_emitted": self._events_emitted,
            "control_hooks_configured": bool(self.settings.rynlo_control_start_cmd),
        }


class LocalApiAdapter(BaseRynloAdapter):
    """Connects to a local Rynlo HTTP/SSE API (e.g. http://127.0.0.1:11435)."""

    name = "local_api"

    def __init__(self, settings: Settings, emit: EventEmitter) -> None:
        super().__init__(settings, emit)
        self._base_url = settings.rynlo_local_api_url.rstrip("/")
        self._headers: dict[str, str] = {}
        if settings.rynlo_local_api_key:
            self._headers["Authorization"] = f"Bearer {settings.rynlo_local_api_key}"
        self._client: httpx.AsyncClient | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._connected = False
        self._last_error: str | None = None

    async def start(self) -> None:
        self._stop_event.clear()
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers,
            timeout=httpx.Timeout(10.0, read=None),
        )
        self._task = asyncio.create_task(self._stream_loop(), name="rynlo-local-api")
        logger.info("LocalApiAdapter targeting %s", self._base_url)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._client:
            await self._client.aclose()
            self._client = None

    async def _stream_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            assert self._client is not None
            try:
                async with self._client.stream("GET", "/events") as resp:
                    if resp.status_code == 200:
                        self._connected = True
                        self._last_error = None
                        backoff = 1.0
                        async for line in resp.aiter_lines():
                            if self._stop_event.is_set():
                                break
                            if not line or line.startswith(":"):
                                continue
                            payload = line[5:].strip() if line.startswith("data:") else line
                            event = parse_log_line(payload)
                            if event is not None:
                                event.source = self.name
                                await self.emit(event)
                        continue
                    self._connected = False
                    self._last_error = f"HTTP {resp.status_code} from {self._base_url}/events"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)

            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 15.0)

    async def start_run(
        self,
        prompt: str = "",
        model: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        if self._client is None:
            raise AdapterControlError("LocalApiAdapter is not started.")

        run_id = new_id("run")
        try:
            resp = await self._client.post(
                "/api/runs",
                json={
                    "run_id": run_id,
                    "prompt": prompt,
                    "model": model,
                    "metadata": metadata or {},
                },
                timeout=5.0,
            )
        except Exception as exc:
            self._last_error = f"start_run forward failed: {exc}"
            raise AdapterControlError(f"Failed to reach local Rynlo API: {exc}") from exc

        if not resp.is_success:
            self._last_error = f"start_run rejected with HTTP {resp.status_code}"
            raise AdapterControlError(
                f"Local Rynlo API rejected start_run (HTTP {resp.status_code})."
            )

        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("run_id"):
                run_id = str(body["run_id"])
        except ValueError:
            pass

        await self.emit(
            LLMEvent(
                run_id=run_id,
                event_type=EventType.REQUEST_RECEIVED,
                model=model,
                prompt=prompt,
                metadata=metadata or {},
                source=self.name,
            )
        )
        return run_id

    async def _forward_stop(self, run_id: str, action: str, event_type: EventType) -> bool:
        if self._client is None:
            raise AdapterControlError("LocalApiAdapter is not started.")

        try:
            resp = await self._client.post(f"/api/runs/{run_id}/{action}", timeout=5.0)
        except Exception as exc:
            self._last_error = f"{action}_run forward failed: {exc}"
            raise AdapterControlError(f"Failed to reach local Rynlo API: {exc}") from exc

        if not resp.is_success:
            self._last_error = f"{action}_run rejected with HTTP {resp.status_code}"
            raise AdapterControlError(
                f"Local Rynlo API rejected {action}_run (HTTP {resp.status_code})."
            )

        await self.emit(
            LLMEvent(run_id=run_id, event_type=event_type, source=self.name)
        )
        return True

    async def stop_run(self, run_id: str) -> bool:
        return await self._forward_stop(run_id, "stop", EventType.STOPPED)

    async def cancel_run(self, run_id: str) -> bool:
        return await self._forward_stop(run_id, "cancel", EventType.CANCELLED)

    def health(self) -> dict[str, Any]:
        return {
            "adapter": self.name,
            "base_url": self._base_url,
            "status": "connected" if self._connected else "reconnecting",
            "last_error": self._last_error,
        }


class MockAdapter(BaseRynloAdapter):
    """Simulates realistic token-by-token LLM runs for setup verification and testing."""

    name = "mock"

    def __init__(self, settings: Settings, emit: EventEmitter) -> None:
        super().__init__(settings, emit)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._stop_flags: dict[str, str] = {}

    async def start(self) -> None:
        logger.info("MockAdapter ready (simulated LLM streaming enabled)")

    async def stop(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        self._stop_flags.clear()

    async def start_run(
        self,
        prompt: str = "",
        model: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        run_id = new_id("run")
        chosen_model = model or "rynlo-local-8b"
        chosen_prompt = prompt.strip() or "Verify live Rynlo Remote streaming connection."

        task = asyncio.create_task(
            self._simulate_run(run_id, chosen_model, chosen_prompt, metadata or {}),
            name=f"mock-run-{run_id}",
        )
        self._tasks[run_id] = task
        return run_id

    async def _simulate_run(
        self,
        run_id: str,
        model: str,
        prompt: str,
        metadata: dict[str, Any],
    ) -> None:
        try:
            await self.emit(
                LLMEvent(
                    run_id=run_id,
                    event_type=EventType.REQUEST_RECEIVED,
                    model=model,
                    prompt=prompt,
                    metadata=metadata,
                    source=self.name,
                )
            )
            await asyncio.sleep(0.15)
            await self.emit(
                LLMEvent(
                    run_id=run_id,
                    event_type=EventType.MODEL_RUNNING,
                    model=model,
                    source=self.name,
                )
            )

            tokens = [
                "Rynlo ",
                "Remote ",
                "stream ",
                "verified. ",
                "Your ",
                "home ",
                "laptop ",
                "is ",
                "connected ",
                "over ",
                "the ",
                "private ",
                "tunnel ",
                "and ",
                "streaming ",
                "tokens ",
                "in ",
                "real ",
                "time.",
            ]
            collected: list[str] = []
            for tok in tokens:
                flag = self._stop_flags.get(run_id)
                if flag == "stop":
                    await self.emit(
                        LLMEvent(run_id=run_id, event_type=EventType.STOPPED, model=model, source=self.name)
                    )
                    return
                if flag == "cancel":
                    await self.emit(
                        LLMEvent(run_id=run_id, event_type=EventType.CANCELLED, model=model, source=self.name)
                    )
                    return
                await asyncio.sleep(0.08)
                collected.append(tok)
                await self.emit(
                    LLMEvent(
                        run_id=run_id,
                        event_type=EventType.TOKEN,
                        model=model,
                        token=tok,
                        source=self.name,
                    )
                )

            await self.emit(
                LLMEvent(
                    run_id=run_id,
                    event_type=EventType.COMPLETED,
                    model=model,
                    output="".join(collected),
                    source=self.name,
                )
            )
        except asyncio.CancelledError:
            await self.emit(
                LLMEvent(run_id=run_id, event_type=EventType.CANCELLED, model=model, source=self.name)
            )
            raise
        finally:
            self._tasks.pop(run_id, None)
            self._stop_flags.pop(run_id, None)

    async def stop_run(self, run_id: str) -> bool:
        if run_id in self._tasks:
            self._stop_flags[run_id] = "stop"
            return True
        await self.emit(LLMEvent(run_id=run_id, event_type=EventType.STOPPED, source=self.name))
        return True

    async def cancel_run(self, run_id: str) -> bool:
        task = self._tasks.get(run_id)
        if task:
            self._stop_flags[run_id] = "cancel"
            task.cancel()
            return True
        await self.emit(LLMEvent(run_id=run_id, event_type=EventType.CANCELLED, source=self.name))
        return True

    def health(self) -> dict[str, Any]:
        return {
            "adapter": self.name,
            "status": "ready",
            "active_simulated_runs": len(self._tasks),
        }


def create_adapter(settings: Settings, emit: EventEmitter) -> BaseRynloAdapter:
    """Instantiate the configured Rynlo adapter."""
    if settings.adapter_mode == "log_tail":
        return LogTailAdapter(settings, emit)
    if settings.adapter_mode == "local_api":
        return LocalApiAdapter(settings, emit)
    if settings.adapter_mode == "mock":
        return MockAdapter(settings, emit)
    raise ValueError(f"Unsupported adapter mode: {settings.adapter_mode}")
