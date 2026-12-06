"""Compacts the brain's conversation at night, before it slows the replies.

The brain is one session that never ends, so its context only grows: at 229k
tokens (35 days) the first reply word took 3-5 s warm and 6-7 s cold, and the
wait notice fired on almost every turn. /compact brought it to 30k and 1.2 s
(2026-12-06 live). The CLI's own auto-compaction would not help: on a 1M-token
model its threshold is 967k.

So the host compacts: in the night window, when the context is above a size.
Compaction brings it below that size, which is what keeps a night from
compacting twice - there is no "done today" state. It takes about a minute and
holds the turn lock; at night nobody waits for it, and the morning's first turn
pays the cold cache either way.
"""

import asyncio
import datetime
import sys
import time
from dataclasses import dataclass
from typing import Protocol


class compactable(Protocol):
    async def context_tokens(self) -> int: ...

    async def compact(self) -> None: ...


@dataclass(frozen=True)
class compact_policy:
    # Local hours, start inclusive, end exclusive.
    start_hour: int
    end_hour: int
    above_tokens: int
    interval_seconds: float


def in_window(now: datetime.datetime, policy: compact_policy) -> bool:
    return policy.start_hour <= now.hour < policy.end_hour


def log(message: str) -> None:
    print(f"[compactor] {message}", file=sys.stderr, flush=True)


class compactor:
    def __init__(self, agent: compactable, policy: compact_policy) -> None:
        self.agent = agent
        self.policy = policy

    async def tick(self, now: datetime.datetime) -> None:
        if not in_window(now, self.policy):
            return

        before = await self.agent.context_tokens()

        if before <= self.policy.above_tokens:
            return

        log(f"context {before} tokens > {self.policy.above_tokens}; compacting")
        started = time.monotonic()
        await self.agent.compact()
        after = await self.agent.context_tokens()
        log(f"compacted {before} -> {after} tokens in {time.monotonic() - started:.0f}s")

    async def run(self) -> None:
        while True:
            # Loud and retried at the next tick: an exception here would otherwise
            # end the task without a word, and the brain would just get slower.
            try:
                await self.tick(datetime.datetime.now())
            except Exception as error:  # noqa: BLE001
                log(f"compaction failed: {type(error).__name__}: {error}")

            await asyncio.sleep(self.policy.interval_seconds)
