import asyncio
import datetime
import json
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app.switcher import device_events, parse_request, switch_timing, switcher, wait_until_quiet

fast = switch_timing(settle_seconds=0.05, limit_seconds=1.0, stale_seconds=120.0)


async def scripted(events: list[tuple[float, dict]]) -> AsyncIterator[dict]:
    """Each event after its delay, then silence (the stream stays open)."""
    for delay, event in events:
        await asyncio.sleep(delay)
        yield event

    await asyncio.sleep(3600)


def busy_then_quiet() -> list[tuple[float, dict]]:
    # A turn still streaming, then the speaker playing its last sentence.
    return [
        (0.0, {"kind": "stream_hello", "protocol_version": 1, "active_turn": {"turn_id": "t"}}),
        (0.02, {"kind": "turn_ended", "turn_id": "t"}),
        (0.02, {"kind": "device_state", "phase": "speaking"}),
        (0.2, {"kind": "device_state", "phase": "listening"}),
    ]


def test_parse_request_accepts_only_known_targets() -> None:
    assert parse_request('{"to": "record"}') == "record"

    with pytest.raises(ValueError):
        parse_request('{"to": "stack"}')

    with pytest.raises(KeyError):
        parse_request('{"target": "record"}')


def test_waits_through_the_turn_and_the_speech() -> None:
    started = time.monotonic()
    asyncio.run(wait_until_quiet(scripted(busy_then_quiet()), 0.05))

    # 0.24 s of busy events plus the settle; returning earlier would cut the sentence.
    assert time.monotonic() - started >= 0.29


def test_a_quiet_device_switches_after_the_settle() -> None:
    hello = [(0.0, {"kind": "stream_hello", "protocol_version": 1, "active_turn": None})]
    started = time.monotonic()
    asyncio.run(wait_until_quiet(scripted(hello), 0.05))

    assert time.monotonic() - started < 0.5


def make_switcher(home: Path, events: list[tuple[float, dict]], log: list[str]) -> switcher:
    return switcher(
        home,
        lambda: scripted(events),
        lambda summary: log.append(f"record {summary}"),
        lambda target: log.append(f"launch {target}"),
        fast,
    )


def test_a_request_launches_after_the_device_is_quiet(tmp_path: Path) -> None:
    (tmp_path / "switch.json").write_text(json.dumps({"to": "record"}), encoding="utf-8")
    log: list[str] = []

    now = time.time()

    asyncio.run(make_switcher(tmp_path, busy_then_quiet(), log).tick(now))

    assert log == ["record 전환 요청: record", "launch record"]
    # Taken: the stack that comes back must not switch again, and the home's git
    # still sees the request (written and taken within one turn) - every time,
    # since the time taken differs.
    assert not (tmp_path / "switch.json").exists()
    assert json.loads((tmp_path / "switch.done.json").read_text(encoding="utf-8")) == {
        "to": "record",
        "taken_at": datetime.datetime.fromtimestamp(now).isoformat(timespec="seconds"),
    }


def test_a_stuck_turn_switches_at_the_limit(tmp_path: Path) -> None:
    (tmp_path / "switch.json").write_text(json.dumps({"to": "record"}), encoding="utf-8")
    stuck = [(0.0, {"kind": "stream_hello", "protocol_version": 1, "active_turn": {"turn_id": "t"}})]
    log: list[str] = []

    asyncio.run(make_switcher(tmp_path, stuck, log).tick(time.time()))

    assert log[-1] == "launch record"


@pytest.mark.parametrize(
    ("payload", "age_seconds", "reason"),
    [
        ('{"to": "stack"}', 0, "unreadable"),
        ("not json", 0, "unreadable"),
        ('{"to": "record"}', 300, "stale"),
    ],
)
def test_bad_or_stale_requests_are_moved_aside(tmp_path: Path, payload: str, age_seconds: int, reason: str) -> None:
    request = tmp_path / "switch.json"
    request.write_text(payload, encoding="utf-8")
    written = time.time() - age_seconds
    os.utime(request, (written, written))
    log: list[str] = []

    asyncio.run(make_switcher(tmp_path, busy_then_quiet(), log).tick(time.time()))

    assert len(log) == 1 and log[0].startswith(f"record 전환 요청 거부: {reason}")
    assert (tmp_path / "switch.failed.json").read_text(encoding="utf-8") == payload
    assert not request.exists()


def test_device_events_reads_data_lines_only() -> None:
    body = (
        "retry: 1000\n\n"
        'data: {"kind": "stream_hello", "protocol_version": 1, "active_turn": null}\n\n'
        ": ping\n\n"
        'id: 7\ndata: {"kind": "device_state", "phase": "speaking"}\n\n'
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body)))

    async def collect() -> list[dict]:
        return [event async for event in device_events(http, "http://backend/api/events")]

    assert [event["kind"] for event in asyncio.run(collect())] == ["stream_hello", "device_state"]
