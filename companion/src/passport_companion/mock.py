"""Deterministic in-memory player; never controls Windows or produces audio."""
from __future__ import annotations

from dataclasses import replace
from collections.abc import Callable
import time

from .models import Capabilities, ControlResult, PlaybackSnapshot, PlaybackStatus, SeekRequest, Track


class MockSpotifyAdapter:
    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock if clock is not None else time.monotonic
        self.state = PlaybackSnapshot(
            Track("Fictional Sunrise", "Example Artist", "Synthetic Album", 180_000),
            PlaybackStatus.PLAYING, 30_000,
            Capabilities(seek=True, next=True, previous=True, play=True, pause=True),
            connection_id=1, track_revision=1,
        )
        self.calls: list[tuple[str, int | None]] = []
        self.fail: set[str] = set()

    def snapshot(self) -> PlaybackSnapshot:
        return self.state

    def _command(self, action: str, position: int | None = None) -> ControlResult:
        self.calls.append((action, position))
        if not self.state.connected:
            return ControlResult(action, False, "not_connected")
        capability = "seek" if action == "seek_zero" else action
        if not getattr(self.state.capabilities, capability):
            return ControlResult(action, False, "not_supported")
        if action in self.fail:
            return ControlResult(action, False, "command_rejected")
        if action in {"play", "pause"}:
            status = PlaybackStatus.PLAYING if action == "play" else PlaybackStatus.PAUSED
            self.state = replace(self.state, status=status)
        elif action in {"next", "previous"}:
            assert self.state.track is not None
            self.state = replace(self.state, track=replace(self.state.track, title=f"Fictional {action}"),
                                 position_ms=0, track_revision=self.state.track_revision + 1)
        else:
            self.state = replace(self.state, position_ms=position or 0)
        return ControlResult(action, True, detail="Mock only; not Windows verification", observed=True)

    def play(self) -> ControlResult:
        return self._command("play")

    def pause(self) -> ControlResult:
        return self._command("pause")

    def next(self) -> ControlResult:
        return self._command("next")

    def previous(self, *, expected_identity: tuple[object, ...] | None = None,
                 valid_until: float | None = None) -> ControlResult:
        if expected_identity is not None and expected_identity != self.state.identity:
            return ControlResult("previous", False, "state_changed")
        if valid_until is not None and self._clock() > valid_until:
            return ControlResult("previous", False, "window_expired")
        return self._command("previous")

    def seek(self, position_ms: int, *,
             expected_identity: tuple[object, ...] | None = None) -> ControlResult:
        action = "seek_zero" if position_ms == 0 else "seek"
        if expected_identity is not None and expected_identity != self.state.identity:
            return ControlResult(action, False, "state_changed")
        return self._command(action, position_ms)

    def request_seek(self, position_ms: int, *,
                     expected_identity: tuple[object, ...] | None = None) -> SeekRequest:
        before = self.snapshot()
        dispatched_at = self._clock()
        result = self.seek(position_ms, expected_identity=expected_identity)
        if result.ok:
            result = ControlResult(result.action, True, detail=result.detail,
                                   accepted=True, pending=True)
        return SeekRequest(result, position_ms, before, dispatched_at)

    def observe_seek(self, request: SeekRequest, *,
                     cancelled: Callable[[], bool] = lambda: False) -> ControlResult:
        if not request.result.accepted:
            return request.result
        action = request.result.action
        if cancelled():
            return ControlResult(action, True, accepted=True, reason="superseded")
        state = self.snapshot()
        if request.before is None or state.identity != request.before.identity:
            return ControlResult(action, False, "state_changed", accepted=True)
        if state.position_ms != request.position_ms:
            return ControlResult(action, True, accepted=True, reason="confirmation_timeout")
        return ControlResult(action, True, detail="Mock only; not Windows verification", observed=True)

    def close(self) -> None:
        self.state = PlaybackSnapshot(connection_id=self.state.connection_id + 1)
