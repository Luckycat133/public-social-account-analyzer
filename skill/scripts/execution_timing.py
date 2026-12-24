"""Small, monotonic execution-timing ledger for committed task artifacts."""

from __future__ import annotations

import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Iterator

_NS_PER_MS = 1_000_000


def _allocate_largest_remainder_ms(
    phase_items: list[tuple[str, int]], target_total_ms: int
) -> dict[str, int]:
    """Allocate integer milliseconds across phases so their sum equals target_total_ms."""
    if not phase_items:
        return {}
    base_ms = {name: phase_ns // _NS_PER_MS for name, phase_ns in phase_items}
    remainder_ms = target_total_ms - sum(base_ms.values())
    priority_order = sorted(
        phase_items,
        key=lambda item: (-(item[1] % _NS_PER_MS), -item[1], item[0]),
    )
    if remainder_ms >= 0:
        rounds, extra = divmod(remainder_ms, len(phase_items))
        bonus_names = {name for name, _ns in priority_order[:extra]}
        return {
            name: base_ms[name] + rounds + (1 if name in bonus_names else 0)
            for name, _ns in phase_items
        }
    total_phase_ns = sum(phase_ns for _name, phase_ns in phase_items)
    if total_phase_ns <= 0:
        return {name: 0 for name, _ns in phase_items}
    scaled_floor = {
        name: (phase_ns * target_total_ms) // total_phase_ns
        for name, phase_ns in phase_items
    }
    scaled_priority = sorted(
        phase_items,
        key=lambda item: (-((item[1] * target_total_ms) % total_phase_ns), -item[1], item[0]),
    )
    extra = max(0, target_total_ms - sum(scaled_floor.values()))
    bonus_names = {name for name, _ns in scaled_priority[:extra]}
    return {
        name: scaled_floor[name] + (1 if name in bonus_names else 0)
        for name, _ns in phase_items
    }


class ExecutionTimer:
    """Record wall-clock bounds and non-negative phase durations in milliseconds."""

    def __init__(self, *, wall_timezone: tzinfo = timezone.utc) -> None:
        self._wall_timezone = wall_timezone
        self._started_at = datetime.now(wall_timezone)
        self._started_ns = time.monotonic_ns()
        self._phase_durations_ns: dict[str, int] = {}

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Measure one phase; repeated uses of the same name are accumulated."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("phase name must be a non-empty string")
        started_ns = time.monotonic_ns()
        try:
            yield
        finally:
            elapsed_ns = max(0, time.monotonic_ns() - started_ns)
            self._phase_durations_ns[name] = (
                self._phase_durations_ns.get(name, 0) + elapsed_ns
            )

    def snapshot(self) -> dict[str, object]:
        """Return a JSON-safe snapshot without stopping future measurements."""
        duration_ns = max(0, time.monotonic_ns() - self._started_ns)
        ended_at = datetime.now(self._wall_timezone)
        if ended_at < self._started_at:
            ended_at = self._started_at + timedelta(microseconds=duration_ns // 1_000)
        duration_ms = duration_ns // _NS_PER_MS
        phase_items = sorted(self._phase_durations_ns.items())
        phase_durations_ms = _allocate_largest_remainder_ms(phase_items, duration_ms)
        return {
            "started_at": self._started_at.isoformat(),
            "ended_at": ended_at.isoformat(),
            "duration_ms": duration_ms,
            "phase_durations_ms": phase_durations_ms,
        }
