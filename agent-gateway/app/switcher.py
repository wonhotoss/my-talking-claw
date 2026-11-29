"""Hands the device to another app on the brain's request: <home>/switch.json.

The recorder (scripts/rpi-record.sh, the family hotword recordings) is not a tool
of the brain but an app beside it: the stack goes down, the recorder comes up, and
the recorder's own screen has the button back. The brain cannot run that (no Bash),
so it asks with a file:

    switch.json   {"to": "record"}

The brain announces the switch in one sentence first, and that sentence must be
heard, so the gateway waits until the device has stopped talking. Then it runs
`scripts/rpi-switch.sh record` in a session of its own: the switch takes this
gateway down with the stack (rpi-switch.sh: the other side down, then the target
up; its log is ~/claw-data/switch.log).

A taken request becomes switch.done.json, with the time it was taken. A request older than `stale_seconds`
is never acted on - after the recorder hands back, a leftover file must not switch
again. Like the scheduler, a bad file is moved aside (switch.failed.json) loudly
instead of crashing: its author is the model.
"""

import asyncio
import datetime
import json
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

targets = ("record",)


@dataclass(frozen=True)
class switch_timing:
    # Quiet this long (no turn, not speaking) means the announcement was heard:
    # covers the TTS fetch between the brain's last sentence and the speaker.
    settle_seconds: float
    # Switch anyway after this long: a stuck turn must not keep the request forever.
    limit_seconds: float
    stale_seconds: float


@dataclass
class quiet_tracker:
    """Whether the device is busy, from the backend's event stream."""

    active: bool
    speaking: bool

    def feed(self, event: dict) -> None:
        kind = event["kind"]

        if kind == "stream_hello":
            self.active = event["active_turn"] is not None
        elif kind == "turn_started":
            self.active = True
        elif kind == "turn_ended":
            self.active = False
        elif kind == "device_state":
            self.speaking = event["phase"] == "speaking"

    @property
    def quiet(self) -> bool:
        return not self.active and not self.speaking


async def wait_until_quiet(events: AsyncIterator[dict], settle_seconds: float) -> None:
    """Returns once the device has been quiet for settle_seconds in a row."""
    tracker = quiet_tracker(active=False, speaking=False)

    while True:
        try:
            event = await asyncio.wait_for(anext(events), settle_seconds if tracker.quiet else None)
        except asyncio.TimeoutError:
            return

        tracker.feed(event)


async def device_events(http: httpx.AsyncClient, url: str) -> AsyncIterator[dict]:
    """The backend's SSE stream as events. Keepalive comments and retry lines are skipped."""
    async with http.stream("GET", url, timeout=None) as response:
        response.raise_for_status()

        async for line in response.aiter_lines():
            if line.startswith("data:"):
                yield json.loads(line[len("data:"):])


def parse_request(text: str) -> str:
    target = json.loads(text)["to"]

    if target not in targets:
        raise ValueError(f"to must be one of {targets}, got {target!r}")

    return target


def launch_script(script: Path, target: str) -> None:
    # A session of its own: the switch kills the tmux session this gateway runs in.
    subprocess.Popen(
        [str(script), target],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def log(message: str) -> None:
    print(f"[switcher] {message}", file=sys.stderr, flush=True)


class switcher:
    def __init__(
        self,
        home: Path,
        events: Callable[[], AsyncIterator[dict]],
        record: Callable[[str], object],
        launch: Callable[[str], None],
        timing: switch_timing,
    ) -> None:
        self.request = home / "switch.json"
        # Moved, not deleted: the brain writes and the host takes the request in
        # one turn, so a deleted file would leave the home's git with no trace.
        self.accepted = home / "switch.done.json"
        self.rejected = home / "switch.failed.json"
        self.events = events
        # Called with a summary, so the home's history shows the request and its fate.
        self.record = record
        self.launch = launch
        self.timing = timing

    def reject(self, reason: str) -> None:
        log(f"{self.request.name}: {reason}; moved to {self.rejected.name}")
        self.request.replace(self.rejected)
        self.record(f"전환 요청 거부: {reason}")

    async def tick(self, now: float) -> None:
        if not self.request.exists():
            return

        age = now - self.request.stat().st_mtime

        try:
            target = parse_request(self.request.read_text(encoding="utf-8"))
        except (ValueError, KeyError, TypeError) as error:
            self.reject(f"unreadable ({error})")
            return

        if age > self.timing.stale_seconds:
            self.reject(f"stale ({age:.0f}s old)")
            return

        # With the time taken, so every request is a change git can see.
        taken_at = datetime.datetime.fromtimestamp(now).isoformat(timespec="seconds")
        self.accepted.write_text(json.dumps({"to": target, "taken_at": taken_at}), encoding="utf-8")
        self.request.unlink()
        self.record(f"전환 요청: {target}")
        log(f"switch to {target} requested; waiting for the device to go quiet")

        try:
            await asyncio.wait_for(
                wait_until_quiet(self.events(), self.timing.settle_seconds),
                self.timing.limit_seconds,
            )
        except asyncio.TimeoutError:
            log(f"still busy after {self.timing.limit_seconds:.0f}s; switching anyway")
        except httpx.HTTPError as error:
            log(f"device events unavailable ({error}); switching anyway")

        log(f"switching to {target}")

        try:
            self.launch(target)
        except OSError as error:
            log(f"could not start the switch: {error}")

    async def run(self, interval_seconds: float) -> None:
        while True:
            await self.tick(time.time())
            await asyncio.sleep(interval_seconds)
