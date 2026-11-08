"""libspotifyctl 0.3.4 boundary: linearized dispatch, observation and timeline anchoring.

Native transport calls only DISPATCH SMTC asynchronous requests; upstream discards
the WinRT boolean, so a native ``true`` means "accepted", never "done".
libspotifyctl 0.3.4 also does not expose SMTC TimelineProperties.LastUpdatedTime.
The most precise local timing available is the monotonic time at which a native
state callback delivered a timeline sample; it is recorded and kept separate from
the time this adapter merely read the sample.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Protocol

from .models import Capabilities, ControlResult, PlaybackSnapshot, PlaybackStatus, SeekRequest, Track

log = logging.getLogger(__name__)
MAX_ARTWORK_BYTES = 4 * 1024 * 1024
# Clock/sample granularity for "a FRESH post-dispatch sample is consistent with the
# requested position". Never applied to an unchanged (old) timeline value.
SEEK_SAMPLE_SLACK_MS = 50
_RECEIPT_LIMIT = 32
_GATE_ATTEMPTS = 3
_STATUS = {1: PlaybackStatus.STOPPED, 2: PlaybackStatus.PAUSED,
           3: PlaybackStatus.PLAYING, 4: PlaybackStatus.CHANGING}
_FAILURE_DETAILS = {
    "confirmation_timeout": "Request accepted; effect not observed before the deadline",
    "snapshot_unstable": "Request accepted; player state kept changing while being read",
    "disconnected": "Player disconnected after the request was accepted",
    "track_changed": "Track identity changed after the request was accepted",
}
_SEEK_UNCONFIRMED = {
    "confirmation_timeout": "Seek accepted; no fresh timeline sample proved the position yet",
    "snapshot_unstable": "Seek accepted; player state kept changing while being read",
    "superseded": "Seek accepted; a newer command superseded its observation",
}

class NativeClient(Protocol):
    def start(self) -> None: ...
    def close(self) -> None: ...
    def latest_state(self) -> Any: ...
    @property
    def position_smooth_ms(self) -> int: ...
    def play(self) -> bool: ...
    def pause(self) -> bool: ...
    def next(self) -> bool: ...
    def previous(self) -> bool: ...
    def seek_ms(self, position_ms: int) -> bool: ...
    def on_closed(self, callback: Callable[[], None]) -> int: ...
    def on_opened(self, callback: Callable[[], None]) -> int: ...
    def on_track_changed(self, callback: Callable[..., None]) -> int: ...


class SpotifyUnavailable(RuntimeError):
    pass


def _create_client() -> NativeClient:
    if sys.platform != "win32":
        raise SpotifyUnavailable("Windows x64 and Spotify Desktop are required")
    try:
        from libspotifyctl import SpotifyClient
        return SpotifyClient()
    except (ImportError, OSError, MemoryError) as exc:
        raise SpotifyUnavailable(f"libspotifyctl could not load: {type(exc).__name__}") from exc


def _timeline_key(raw: Any) -> tuple[Any, ...]:
    return (raw.title, raw.artist, raw.album, int(raw.duration_ms), int(raw.status), int(raw.position_ms))


class WindowsSpotifyAdapter:
    def __init__(
        self,
        client: NativeClient | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        startup_timeout: float = 3.0,
        confirmation_timeout: float = 2.0,
    ) -> None:
        if startup_timeout < 0 or confirmation_timeout <= 0:
            raise ValueError("Invalid timeout")
        self._clock, self._sleep = clock, sleep
        self._timeout = confirmation_timeout
        self._client = client if client is not None else _create_client()
        # Lock order: command -> I/O -> state. Callbacks take state only.
        self._lock = threading.RLock()
        self._io_lock = threading.RLock()
        self._command_lock = threading.RLock()
        self._generation = 0
        self._position_anchor: tuple[tuple[object, ...], int, float, str] | None = None
        self._receipts: OrderedDict[tuple[Any, ...], float] = OrderedDict()
        self._has_snapshot = False
        self._connection_id = 1
        self._track_revision = 0
        self._key: tuple[object, ...] | None = None
        self._closed = False
        self._native_disconnected = False
        try:
            self._client.on_closed(self._on_closed)
            self._client.on_opened(self._on_opened)
            self._client.on_track_changed(self._on_track_changed)
            state_subscription = getattr(self._client, "on_state_changed", None)
            if state_subscription is not None:
                state_subscription(self._on_state_changed)
            self._client.start()
            end = self._clock() + startup_timeout
            stable_key: tuple[object, ...] | None = None
            stable_since = self._clock()
            while self._clock() < end:
                state = self.snapshot()
                key = state.track.key if state.track else None
                if key != stable_key:
                    stable_key, stable_since = key, self._clock()
                if state.connected and key is not None and self._clock() - stable_since >= 0.15:
                    break
                self._sleep(min(0.05, max(0, end - self._clock())))
        except Exception as exc:
            self._client.close()
            raise SpotifyUnavailable(f"Spotify initialization failed: {type(exc).__name__}") from exc

    def _on_closed(self) -> None:
        with self._lock:
            self._generation += 1
            self._connection_id += 1
            self._key = None
            self._position_anchor = None
            self._receipts.clear()
            self._native_disconnected = True

    def _on_opened(self) -> None:
        with self._lock:
            self._generation += 1
            self._connection_id += 1
            self._position_anchor = None
            self._receipts.clear()
            self._native_disconnected = False

    def _on_track_changed(self, *_states: object) -> None:
        with self._lock:
            self._generation += 1
            self._track_revision += 1
            self._position_anchor = None

    def _on_state_changed(self, state: object) -> None:
        # Receipt time is taken first, as close as possible to the native delivery.
        received_at = self._clock()
        try:
            key = _timeline_key(state)
        except (AttributeError, TypeError, ValueError):
            key = None
        with self._lock:
            self._generation += 1
            if key is not None:
                self._receipts[key] = received_at
                self._receipts.move_to_end(key)
                while len(self._receipts) > _RECEIPT_LIMIT:
                    self._receipts.popitem(last=False)

    @staticmethod
    def _fields(raw: Any) -> tuple[Any, ...]:
        return (raw.title, raw.artist, raw.album, int(raw.status), int(raw.position_ms),
                int(raw.duration_ms), bool(raw.can_seek), bool(raw.can_skip_next),
                bool(raw.can_skip_prev), bool(raw.is_ad), raw.album_art)

    def snapshot(self) -> PlaybackSnapshot:
        # Native reads happen under the I/O lock only. The two reads bracket the
        # smooth position and must match within one unchanged generation.
        with self._io_lock:
            try:
                for _attempt in range(3):
                    with self._lock:
                        if self._closed or self._native_disconnected:
                            return PlaybackSnapshot(connection_id=self._connection_id, error="not_connected")
                        generation = self._generation
                    first = self._fields(self._client.latest_state())
                    smooth = max(0, int(self._client.position_smooth_ms))
                    second = self._fields(self._client.latest_state())
                    with self._lock:
                        if self._closed or self._native_disconnected:
                            return PlaybackSnapshot(connection_id=self._connection_id, error="not_connected")
                        if generation != self._generation or first != second:
                            continue
                        return self._publish(second, smooth)
                with self._lock:
                    return PlaybackSnapshot(connection_id=self._connection_id, error="snapshot_unstable")
            except Exception as exc:
                with self._lock:
                    self._generation += 1
                    self._connection_id += 1
                    self._key = None
                    self._position_anchor = None
                    connection = self._connection_id
                log.warning("Spotify state read failed (%s)", type(exc).__name__)
                return PlaybackSnapshot(connection_id=connection, error="state_read_failed")

    def _publish(self, fields: tuple[Any, ...], smooth: int) -> PlaybackSnapshot:
        """Build one consistent snapshot. Caller holds the state lock."""
        title, artist, album, code, native_position, raw_duration, seek, next_, previous, ad, art = fields
        now = self._clock()
        if not title:
            if self._key is not None:
                self._generation += 1
                self._connection_id += 1
            self._key = None
            self._position_anchor = None
            return PlaybackSnapshot(connection_id=self._connection_id, error="no_spotify_track")
        status = PlaybackStatus.AD if ad else _STATUS.get(code, PlaybackStatus.STOPPED)
        duration = raw_duration if raw_duration > 0 else None
        track = Track(title, artist, album, duration)
        if track.key != self._key:
            self._track_revision += 1
            self._generation += 1
            self._key = track.key
        raw_position = max(0, native_position)
        sample_key = (self._connection_id, track.key, status, raw_position)
        if self._position_anchor is None or self._position_anchor[0] != sample_key:
            received_at = self._receipts.get((title, artist, album, raw_duration, code, native_position))
            if received_at is not None and received_at <= now:
                # Anchor at native delivery time, not at this (possibly late) read.
                anchor = (sample_key, raw_position, received_at, "callback_receipt")
            elif not self._has_snapshot and status == PlaybackStatus.PLAYING:
                anchor = (sample_key, smooth, now, "native_smooth")
            else:
                anchor = (sample_key, raw_position, now, "snapshot_read")
            self._position_anchor = anchor
        _, base, anchored_at, source = self._position_anchor
        position = base + (max(0, int((now - anchored_at) * 1000))
                           if status == PlaybackStatus.PLAYING else 0)
        self._has_snapshot = True
        if duration is not None:
            position = min(position, duration)
        operable = status not in {PlaybackStatus.AD, PlaybackStatus.CHANGING}
        caps = Capabilities(bool(seek) and operable, bool(next_) and operable,
                            bool(previous) and operable,
                            status in {PlaybackStatus.PAUSED, PlaybackStatus.STOPPED},
                            status == PlaybackStatus.PLAYING)
        if len(art) > MAX_ARTWORK_BYTES:
            art = b""
            log.warning("Native artwork exceeds input limit; discarded")
        return PlaybackSnapshot(track, status, position, caps, art, self._connection_id,
                                self._track_revision, timeline_position_ms=raw_position,
                                generation=self._generation, timeline_received_at=anchored_at,
                                timeline_source=source, observed_at=now)

    @staticmethod
    def _identity_error(expected: tuple[object, ...], actual: tuple[object, ...] | None) -> str:
        return "state_changed" if actual is not None and actual[0] == expected[0] else "disconnected"

    def _dispatch(self, action: str, capability: str, invoke: Callable[[], bool], *,
                  expected_identity: tuple[object, ...] | None = None,
                  valid_until: float | None = None,
                  check: Callable[[PlaybackSnapshot], str | None] | None = None,
                  cancelled: Callable[[], bool] = lambda: False,
                  ) -> tuple[str | None, PlaybackSnapshot, float]:
        """Preflight + gate + native dispatch, linearized with processed callbacks.

        Returns (error, preflight snapshot, dispatch time). error None == accepted.
        A generation bump between preflight and gate re-runs the preflight (bounded)
        instead of failing; identity, deadline and capability are rechecked each time.
        valid_until is inclusive, with no grace after the deadline.
        """
        before = PlaybackSnapshot(error="snapshot_unstable")
        for _attempt in range(_GATE_ATTEMPTS):
            if cancelled():
                return "superseded", before, 0.0
            if valid_until is not None and self._clock() > valid_until:
                return "window_expired", before, 0.0
            before = self.snapshot()
            if before.error == "snapshot_unstable":
                continue
            if not before.connected:
                return "not_connected", before, 0.0
            if expected_identity is not None and before.identity != expected_identity:
                return self._identity_error(expected_identity, before.identity), before, 0.0
            if not getattr(before.capabilities, capability):
                return "not_supported", before, 0.0
            if check is not None and (problem := check(before)) is not None:
                return problem, before, 0.0
            with self._io_lock, self._lock:
                if self._closed or self._native_disconnected:
                    return "disconnected", before, 0.0
                identity = (self._connection_id, self._track_revision, self._key)
                if identity != before.identity:
                    return self._identity_error(before.identity, identity), before, 0.0
                if before.generation != self._generation:
                    continue
                if cancelled():
                    return "superseded", before, 0.0
                dispatched_at = self._clock()
                if valid_until is not None and dispatched_at > valid_until:
                    return "window_expired", before, 0.0
                # Timestamp before invoking: a synchronous callback belongs to this
                # dispatch, and time spent in the native call consumes its budget.
                if not invoke():
                    return "operation_rejected", before, 0.0
                return None, before, dispatched_at
        return "snapshot_unstable", before, 0.0

    def _await_effect(
        self,
        before: PlaybackSnapshot,
        started: float,
        confirm: Callable[[PlaybackSnapshot, float], bool],
        *,
        same_identity: bool = False,
        cancelled: Callable[[], bool] = lambda: False,
        abort: Callable[[], bool] = lambda: False,
    ) -> str:
        """Poll fresh snapshots after an accepted dispatch. Holds no gate lock.

        Outcomes: observed | confirmation_timeout | snapshot_unstable | disconnected |
        track_changed | superseded | aborted. A transient snapshot_unstable is
        retried, never reported as a connection reset.
        """
        deadline = started + self._timeout
        stable_since: float | None = None
        stable_key: tuple[object, ...] | None = None
        unstable = False
        while True:
            if cancelled():
                return "superseded"
            if self._clock() >= deadline:
                return "snapshot_unstable" if unstable else "confirmation_timeout"
            after = self.snapshot()
            now = self._clock()
            if cancelled():
                return "superseded"
            unstable = after.error == "snapshot_unstable"
            if not unstable:
                if not after.connected or after.connection_id != before.connection_id:
                    return "disconnected"
                if same_identity and after.identity != before.identity:
                    return "track_changed"
                observation = (after.track.key if after.track else None, after.status)
                if confirm(after, now) and now < deadline:
                    if stable_since is None or observation != stable_key:
                        stable_since, stable_key = now, observation
                    if now - stable_since >= min(0.15, self._timeout / 2):
                        return "observed"
                else:
                    stable_since, stable_key = None, None
                if abort():
                    return "aborted"
            if now >= deadline:
                return "snapshot_unstable" if unstable else "confirmation_timeout"
            self._sleep(min(0.05, max(0.0, deadline - now)))

    def _execute(
        self,
        action: str,
        capability: str,
        invoke: Callable[[], bool],
        confirm: Callable[[PlaybackSnapshot, PlaybackSnapshot], bool],
        *,
        expected_identity: tuple[object, ...] | None = None,
        valid_until: float | None = None,
    ) -> ControlResult:
        """Play/Pause/Next/Previous: success only after a stable observed effect."""
        with self._command_lock:
            accepted = False
            try:
                error, before, started = self._dispatch(action, capability, invoke,
                                                        expected_identity=expected_identity,
                                                        valid_until=valid_until)
                if error is not None:
                    return ControlResult(action, False, error)
                accepted = True
                outcome = self._await_effect(before, started, lambda after, _now: confirm(before, after))
            except Exception as exc:
                log.warning("Spotify %s failed (%s)", action, type(exc).__name__)
                return ControlResult(action, False, "call_failed", type(exc).__name__, accepted=accepted)
            if outcome == "observed":
                return ControlResult(action, True, detail="Effect observed in a fresh stable state",
                                     observed=True)
            return ControlResult(action, False, outcome, _FAILURE_DETAILS.get(outcome, ""), accepted=True)

    def play(self) -> ControlResult:
        return self._execute("play", "play", self._client.play,
                             lambda _b, a: a.status == PlaybackStatus.PLAYING)

    def pause(self, *, expected_identity: tuple[object, ...] | None = None) -> ControlResult:
        return self._execute("pause", "pause", self._client.pause,
                             lambda _b, a: a.status == PlaybackStatus.PAUSED,
                             expected_identity=expected_identity)

    @staticmethod
    def _track_changed(before: PlaybackSnapshot, after: PlaybackSnapshot) -> bool:
        if before.track is None or after.track is None or after.status == PlaybackStatus.CHANGING:
            return False
        return (before.track.title, before.track.artist, before.track.album) != (
            after.track.title, after.track.artist, after.track.album)

    def next(self) -> ControlResult:
        return self._execute("next", "next", self._client.next, self._track_changed)

    def previous(self, *, expected_identity: tuple[object, ...] | None = None,
                 valid_until: float | None = None) -> ControlResult:
        return self._execute("previous", "previous", self._client.previous, self._track_changed,
                             expected_identity=expected_identity, valid_until=valid_until)

    def request_seek(self, position_ms: int, *,
                     expected_identity: tuple[object, ...] | None = None) -> SeekRequest:
        """Rejected or Accepted, decided at the dispatch gate. Never waits for evidence."""
        valid = not isinstance(position_ms, bool) and isinstance(position_ms, int) and position_ms >= 0
        action = "seek_zero" if position_ms == 0 else "seek"
        if not valid:
            return SeekRequest(ControlResult(action, False, "invalid_position"), 0)

        def check(state: PlaybackSnapshot) -> str | None:
            duration = state.track.duration_ms if state.track else None
            return "invalid_position" if duration is not None and position_ms > duration else None

        with self._command_lock:
            try:
                error, before, dispatched_at = self._dispatch(
                    action, "seek", lambda: self._client.seek_ms(position_ms),
                    expected_identity=expected_identity, check=check)
            except Exception as exc:
                log.warning("Spotify %s failed (%s)", action, type(exc).__name__)
                return SeekRequest(ControlResult(action, False, "call_failed", type(exc).__name__), position_ms)
        if error is not None:
            return SeekRequest(ControlResult(action, False, error), position_ms, before)
        return SeekRequest(ControlResult(action, True, detail="Seek accepted; awaiting timeline evidence",
                                         pending=True), position_ms, before, dispatched_at)

    def observe_seek(self, request: SeekRequest, *,
                     cancelled: Callable[[], bool] = lambda: False) -> ControlResult:
        """Observed only on a FRESH timeline sample (changed raw value) at the target.

        For a fresh sample the lower bound is the target itself and the upper bound
        is target + time since dispatch (when playing) + SEEK_SAMPLE_SLACK_MS. An
        unchanged timeline value, e.g. a track already at 0:00, stays
        accepted-but-unconfirmed: never reported as observed, never as a failure.
        """
        action = request.result.action
        before = request.before
        if not request.result.accepted or before is None:
            return request.result
        target, dispatched_at = request.position_ms, request.dispatched_at
        state_error: str | None = None
        resumed = False

        def confirm(after: PlaybackSnapshot, now: float) -> bool:
            nonlocal state_error, resumed
            if after.status != before.status:
                resumed = before.status == PlaybackStatus.PAUSED and after.status == PlaybackStatus.PLAYING
                state_error = ("pause_not_preserved" if before.status == PlaybackStatus.PAUSED
                               else "playback_state_changed")
                return False
            if (after.timeline_position_ms is None
                    or after.timeline_position_ms == before.timeline_position_ms):
                return False
            received = after.timeline_received_at
            if received is None or not dispatched_at <= received <= now:
                return False
            advance = int((received - dispatched_at) * 1000) if after.status == PlaybackStatus.PLAYING else 0
            return target <= after.timeline_position_ms <= target + advance + SEEK_SAMPLE_SLACK_MS

        try:
            outcome = self._await_effect(before, dispatched_at, confirm, same_identity=True,
                                         cancelled=cancelled, abort=lambda: state_error is not None)
        except Exception as exc:
            log.warning("Spotify %s observation failed (%s)", action, type(exc).__name__)
            return ControlResult(action, False, "call_failed", type(exc).__name__, accepted=True)
        if state_error is not None:
            detail = "Playback state changed after the seek"
            if resumed:
                restoration = self._restore_seek_pause(request, cancelled)
                detail = f"Unexpected resume; pause restoration={restoration}"
            return ControlResult(action, False, state_error, detail, accepted=True)
        if outcome == "observed":
            return ControlResult(action, True, detail="Fresh timeline sample at the requested position",
                                 observed=True)
        if outcome in _SEEK_UNCONFIRMED:
            return ControlResult(action, True, detail=_SEEK_UNCONFIRMED[outcome], reason=outcome)
        return ControlResult(action, False, outcome, _FAILURE_DETAILS.get(outcome, ""), accepted=True)

    def _restore_seek_pause(self, request: SeekRequest, cancelled: Callable[[], bool]) -> str:
        """Restore only this track, within the seek's remaining observation budget."""
        before = request.before
        if before is None:
            return "not_connected"
        deadline = request.dispatched_at + self._timeout
        while True:
            if cancelled():
                return "superseded"
            remaining = deadline - self._clock()
            if remaining <= 0:
                return "window_expired"
            if self._command_lock.acquire(blocking=False):
                break
            self._sleep(min(0.05, remaining))
        try:
            error, paused_before, _started = self._dispatch(
                "pause", "pause", self._client.pause, expected_identity=before.identity,
                valid_until=deadline, cancelled=cancelled)
            if error is not None:
                return error
            return self._await_effect(
                paused_before, request.dispatched_at,
                lambda after, _now: after.status == PlaybackStatus.PAUSED,
                same_identity=True, cancelled=cancelled)
        except Exception as exc:
            log.warning("Spotify pause restoration failed (%s)", type(exc).__name__)
            return "call_failed"
        finally:
            self._command_lock.release()

    def seek(self, position_ms: int, *,
             expected_identity: tuple[object, ...] | None = None) -> ControlResult:
        """Synchronous convenience API; accepted-unconfirmed is successful."""
        return self.observe_seek(self.request_seek(position_ms, expected_identity=expected_identity))

    def close(self) -> None:
        with self._command_lock, self._io_lock:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                self._generation += 1
                self._connection_id += 1
                self._position_anchor = None
            self._client.close()
