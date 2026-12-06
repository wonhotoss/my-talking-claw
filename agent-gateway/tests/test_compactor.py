import asyncio
import datetime
from dataclasses import dataclass, field

from app.compactor import compact_policy, compactor, in_window

policy = compact_policy(start_hour=3, end_hour=5, above_tokens=100_000, interval_seconds=600.0)


def at(hour: int, minute: int) -> datetime.datetime:
    return datetime.datetime(2026, 12, 7, hour, minute)


@dataclass
class fake_agent:
    tokens: int
    calls: list[str] = field(default_factory=list)

    async def context_tokens(self) -> int:
        self.calls.append("size")
        return self.tokens

    async def compact(self) -> None:
        self.calls.append("compact")
        self.tokens = 30_000


def test_the_window_is_start_inclusive_end_exclusive() -> None:
    assert [in_window(at(hour, minute), policy) for hour, minute in [(2, 59), (3, 0), (4, 59), (5, 0)]] == [
        False,
        True,
        True,
        False,
    ]


def test_outside_the_window_nothing_is_asked() -> None:
    agent = fake_agent(tokens=500_000)
    asyncio.run(compactor(agent, policy).tick(at(14, 0)))

    assert agent.calls == []


def test_a_large_context_is_compacted_once_per_night() -> None:
    agent = fake_agent(tokens=229_000)
    brain = compactor(agent, policy)

    asyncio.run(brain.tick(at(3, 0)))
    asyncio.run(brain.tick(at(3, 10)))

    # The second tick finds it small: compaction itself is the "done" mark.
    assert agent.calls == ["size", "compact", "size", "size"]


def test_a_small_context_is_left_alone() -> None:
    agent = fake_agent(tokens=100_000)
    asyncio.run(compactor(agent, policy).tick(at(3, 0)))

    assert agent.calls == ["size"]
