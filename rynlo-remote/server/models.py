"""Pydantic models for LLM events, runs, and API payloads."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str = "evt") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class EventType(str, Enum):
    REQUEST_RECEIVED = "request_received"
    MODEL_RUNNING = "model_running"
    TOKEN = "token"
    COMPLETED = "completed"
    ERROR = "error"
    STOPPED = "stopped"
    CANCELLED = "cancelled"
    STATUS = "status"


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    STOPPED = "stopped"
    CANCELLED = "cancelled"
    ERROR = "error"


class LLMEvent(BaseModel):
    id: str = Field(default_factory=lambda: new_id("evt"))
    run_id: str
    event_type: EventType
    timestamp: str = Field(default_factory=utc_now_iso)
    model: str | None = None
    prompt: str | None = None
    token: str | None = None
    output: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: str = "rynlo"


class RunRecord(BaseModel):
    run_id: str
    status: RunStatus = RunStatus.QUEUED
    model: str | None = None
    prompt: str | None = None
    output: str = ""
    token_count: int = 0
    error: str | None = None
    started_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    completed_at: str | None = None
    duration_ms: int | None = None
    source: str = "rynlo"
    metadata: dict[str, Any] = Field(default_factory=dict)


class LoginRequest(BaseModel):
    token: str = Field(..., min_length=1)


class StartRunRequest(BaseModel):
    prompt: str = Field(default="", max_length=16000)
    model: str | None = Field(default=None, max_length=200)
    metadata: dict[str, Any] = Field(default_factory=dict)


class IngestEventRequest(BaseModel):
    run_id: str = Field(..., min_length=1, max_length=128)
    event_type: EventType
    model: str | None = None
    prompt: str | None = None
    token: str | None = None
    output: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: str = "webhook"
