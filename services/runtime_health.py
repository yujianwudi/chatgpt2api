"""Per-application readiness. Never take the monitor lock to report a stall."""
from __future__ import annotations

import sys
import time
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from threading import get_ident

import anyio

from utils.log import logger


PROBE_INTERVAL_SECONDS = 2.0
POOL_WAIT_SECONDS = 1.0
LOCK_WAIT_SECONDS = 0.5
FAILURE_THRESHOLD = 4
REPORT_INTERVAL_SECONDS = 60.0


def _worker_stacks() -> list[dict[str, object]]:
    # Avoid tracebacks with source lines, full paths, request data or locals.
    stacks: Counter[tuple[str, ...]] = Counter()
    for ident, frame in sys._current_frames().items():
        if ident == get_ident():
            continue
        locations = []
        while frame is not None and len(locations) < 8:
            code = frame.f_code
            locations.append(f"{Path(code.co_filename).name}:{frame.f_lineno}:{code.co_name}")
            frame = frame.f_back
        stacks[tuple(locations)] += 1
    return [{"count": count, "frames": list(stack)} for stack, count in stacks.most_common(32)]


class RuntimeHealth:
    """One bounded sampler, not one worker or lock waiter per HTTP check."""

    def __init__(self, probe_lock: Callable[[float], bool]):
        self._probe_lock = probe_lock
        self._failures = 0
        self._last_report = float("-inf")
        self.ready = False

    @property
    def stalled(self) -> bool:
        return self._failures >= FAILURE_THRESHOLD

    async def _sample(self) -> None:
        started = time.monotonic()
        reason = "worker_pool"
        try:
            # Waiting for capacity is cancellable. Once dispatched, the probe
            # has its own lock timeout and never touches storage or the network.
            with anyio.move_on_after(POOL_WAIT_SECONDS):
                acquired = await anyio.to_thread.run_sync(self._probe_lock, LOCK_WAIT_SECONDS)
                reason = "" if acquired else "state_lock"
        except Exception:
            reason = "probe_error"

        was_stalled = self.stalled
        self.ready = not reason
        self._failures = self._failures + 1 if reason else 0
        # Diagnostic failures (e.g. a restricted frame audit hook) must not
        # cancel the application lifespan or interfere with recovery.
        with suppress(Exception):
            if was_stalled and self.ready:
                logger.info({"event": "runtime_recovered"})
            if self.stalled:
                self._report_stall(reason, started)

    def _report_stall(self, reason: str, started: float) -> None:
        now = time.monotonic()
        if now - self._last_report < REPORT_INTERVAL_SECONDS:
            return
        self._last_report = now
        stats = anyio.to_thread.current_default_thread_limiter().statistics()
        stacks = []
        with suppress(Exception):
            stacks = _worker_stacks()
        logger.warning({
            "event": "runtime_stalled",
            "reason": reason,
            "consecutive_failures": self._failures,
            "probe_ms": int((now - started) * 1000),
            "borrowed": stats.borrowed_tokens,
            "capacity": stats.total_tokens,
            "waiting": stats.tasks_waiting,
            "stacks": stacks,
        })

    async def watch(self, *, task_status=anyio.TASK_STATUS_IGNORED) -> None:
        self._failures = 0
        try:
            await self._sample()
            task_status.started()
            while True:
                await anyio.sleep(PROBE_INTERVAL_SECONDS)
                await self._sample()
        finally:
            self.ready = False
