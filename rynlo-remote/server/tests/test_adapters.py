"""Tests for Rynlo log parsing and pluggable adapters."""

from __future__ import annotations

import asyncio
import json

import pytest

from server.adapters import LogTailAdapter, MockAdapter, parse_log_line
from server.config import Settings
from server.models import EventType, LLMEvent


def test_parse_log_line_jsonl():
    line = json.dumps(
        {
            "run_id": "run_abc",
            "event_type": "token",
            "model": "rynlo-8b",
            "token": "hello ",
        }
    )
    evt = parse_log_line(line)
    assert evt is not None
    assert evt.run_id == "run_abc"
    assert evt.event_type == EventType.TOKEN
    assert evt.model == "rynlo-8b"
    assert evt.token == "hello "


def test_parse_log_line_plain_text():
    e1 = parse_log_line('2026-12-19 INFO request received run_id=r42 model=llama3 prompt="hi"')
    assert e1 is not None
    assert e1.event_type == EventType.REQUEST_RECEIVED
    assert e1.run_id == "r42"
    assert e1.model == "llama3"

    e2 = parse_log_line("2026-12-19 INFO [token] world", active_run_id="r42")
    assert e2 is not None
    assert e2.event_type == EventType.TOKEN
    assert e2.run_id == "r42"
    assert e2.token == "world"

    e3 = parse_log_line("2026-12-19 ERROR Out of VRAM", active_run_id="r42")
    assert e3 is not None
    assert e3.event_type == EventType.ERROR
    assert "VRAM" in (e3.error or "")


@pytest.mark.asyncio
async def test_log_tail_adapter_streams_appended_lines(tmp_path):
    log_file = tmp_path / "rynlo.log"
    log_file.write_text("", encoding="utf-8")

    captured: list[LLMEvent] = []

    async def emit(event: LLMEvent):
        captured.append(event)

    settings = Settings(
        access_token="test-token-1234567890",
        bind_host="127.0.0.1",
        adapter_mode="log_tail",
        rynlo_log_path=str(log_file),
        db_path=":memory:",
        poll_interval_seconds=0.05,
    )
    adapter = LogTailAdapter(settings, emit)
    await adapter.start()
    try:
        await asyncio.sleep(0.1)
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"run_id": "r1", "event_type": "request_received", "model": "m1"}) + "\n")
            fh.write(json.dumps({"run_id": "r1", "event_type": "token", "token": "Hi"}) + "\n")
            fh.write(json.dumps({"run_id": "r1", "event_type": "completed", "output": "Hi"}) + "\n")

        for _ in range(20):
            if len(captured) >= 3:
                break
            await asyncio.sleep(0.05)

        assert [e.event_type for e in captured] == [
            EventType.REQUEST_RECEIVED,
            EventType.TOKEN,
            EventType.COMPLETED,
        ]
        assert adapter.health()["status"] == "watching"

        # Partial line split across two writes should not be dropped
        full_line = json.dumps({"run_id": "r2", "event_type": "token", "token": "split"}) + "\n"
        mid = len(full_line) // 2
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(full_line[:mid])
        await asyncio.sleep(0.12)
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(full_line[mid:])
        for _ in range(20):
            if any(e.run_id == "r2" for e in captured):
                break
            await asyncio.sleep(0.05)
        assert any(e.run_id == "r2" and e.token == "split" for e in captured)
    finally:
        await adapter.stop()


@pytest.mark.asyncio
async def test_log_tail_adapter_reads_rotated_file_from_start(tmp_path):
    first = tmp_path / "rynlo-1.log"
    first.write_text("", encoding="utf-8")

    captured: list[LLMEvent] = []

    async def emit(event: LLMEvent):
        captured.append(event)

    settings = Settings(
        access_token="test-token-1234567890",
        bind_host="127.0.0.1",
        adapter_mode="log_tail",
        rynlo_log_path=str(tmp_path),
        db_path=":memory:",
        poll_interval_seconds=0.05,
    )
    adapter = LogTailAdapter(settings, emit)
    await adapter.start()
    try:
        await asyncio.sleep(0.1)
        # Simulate rotation to a newer file that already has a line written
        second = tmp_path / "rynlo-2.log"
        second.write_text(
            json.dumps({"run_id": "rot1", "event_type": "token", "token": "rotated"}) + "\n",
            encoding="utf-8",
        )
        for _ in range(20):
            if any(e.run_id == "rot1" for e in captured):
                break
            await asyncio.sleep(0.05)
        assert any(e.run_id == "rot1" and e.token == "rotated" for e in captured)
    finally:
        await adapter.stop()


@pytest.mark.asyncio
async def test_mock_adapter_stream_and_cancel():
    captured: list[LLMEvent] = []

    async def emit(event: LLMEvent):
        captured.append(event)

    settings = Settings(
        access_token="test-token-1234567890",
        bind_host="127.0.0.1",
        adapter_mode="mock",
        db_path=":memory:",
    )
    adapter = MockAdapter(settings, emit)
    await adapter.start()
    try:
        run_id = await adapter.start_run(prompt="hello", model="test-model")
        await asyncio.sleep(0.35)
        await adapter.cancel_run(run_id)
        await asyncio.sleep(0.1)

        types = [e.event_type for e in captured if e.run_id == run_id]
        assert EventType.REQUEST_RECEIVED in types
        assert EventType.CANCELLED in types
    finally:
        await adapter.stop()
