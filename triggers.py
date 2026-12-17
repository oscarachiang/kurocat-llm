"""Event-driven trigger manager & world fingerprint."""

from __future__ import annotations

import hashlib
import queue
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from context_watcher import DesktopContext


class TriggerEvent(str, Enum):
    HEARTBEAT = "heartbeat"
    FOREGROUND_CHANGED = "foreground_changed"
    USER_IDLE = "user_idle"
    USER_SPOKE = "user_spoke"
    PET_INTERACTED = "pet_interacted"


IMMEDIATE = {TriggerEvent.USER_SPOKE, TriggerEvent.PET_INTERACTED}


@dataclass
class Event:
    kind: TriggerEvent
    payload: Any = field(default=None)


class EventBus:
    """Thread-safe event queue decoupling desktop sensors from the LLM brain loop."""

    def __init__(self) -> None:
        self._q: queue.Queue[Event] = queue.Queue()

    def emit(self, kind: TriggerEvent, payload: Any = None) -> None:
        self._q.put(Event(kind, payload))

    def drain(self) -> list[Event]:
        out: list[Event] = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                break
        return out


def world_fingerprint(ctx: DesktopContext, screen_hash: str = "") -> str:
    """Coarse SHA-1 signature of active window and idle band."""
    fg = f"{ctx.app_name}|{ctx.category}|{ctx.window_title[:40]}"
    idle_band = str(int(ctx.idle_seconds // 60))
    parts = [fg, idle_band, screen_hash]
    return hashlib.sha1("§".join(parts).encode("utf-8")).hexdigest()[:16]


@dataclass
class WakeDecision:
    wake: bool
    reason: str
    fingerprint: str


class TriggerManager:
    """Decides when to wake the LLM brain using debounce, jittered heartbeat, and diff gating."""

    def __init__(
        self,
        heartbeat_s: float = 2700.0,
        min_interval_s: float = 300.0,
        *,
        clock: Callable[[], float],
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self.heartbeat_s = max(30.0, heartbeat_s)
        self.min_interval_s = max(10.0, min_interval_s)
        self._clock = clock
        self._jitter = jitter or (lambda: 1.0)
        self._last_wake = -1e9
        self._last_heartbeat = clock()
        self._last_fp: str | None = None

    def evaluate(
        self,
        events: list[Event],
        ctx: DesktopContext,
        screen_hash: str = "",
    ) -> WakeDecision:
        now = self._clock()
        fp = world_fingerprint(ctx, screen_hash)
        kinds = {e.kind for e in events}

        if kinds & IMMEDIATE:
            return self._fire(now, fp, f"event:{next(iter(kinds & IMMEDIATE)).value}")

        change_events = kinds - {TriggerEvent.HEARTBEAT}
        if change_events:
            if now - self._last_wake >= self.min_interval_s:
                return self._fire(now, fp, f"event:{next(iter(change_events)).value}")
            return WakeDecision(False, "debounced", fp)

        interval = self.heartbeat_s * self._jitter()
        if now - self._last_heartbeat >= interval:
            self._last_heartbeat = now
            if now - self._last_wake >= self.min_interval_s:
                if fp != self._last_fp:
                    return self._fire(now, fp, "heartbeat:changed")
                if now - self._last_wake >= interval:
                    return self._fire(now, fp, "heartbeat:periodic")
            return WakeDecision(False, "heartbeat:unchanged", fp)

        return WakeDecision(False, "idle", fp)

    def _fire(self, now: float, fp: str, reason: str) -> WakeDecision:
        self._last_wake = now
        self._last_fp = fp
        return WakeDecision(True, reason, fp)
