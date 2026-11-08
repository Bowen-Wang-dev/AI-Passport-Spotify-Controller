"""Three logical buttons; UP is never a generic previous-track media key.

UP state machine (product decision 2026-11-06):
* First UP requests Seek(0) ("restart this song"), also when already at 0:00.
* REJECTED (gate/native refusal, not connected, unsupported) never arms.
* ACCEPTED arms the window for the same track identity. Timeline OBSERVATION
  runs asynchronously; missing evidence is reported as accepted-unconfirmed and
  does not disarm. An observed failure (track/connection change, resumed pause,
  call failure) disarms.
* The 2-second window starts when the adapter reports acceptance, not when
  background observation completes. Native dispatch must also meet the deadline.
* A second UP inside the window on the same identity dispatches Previous with the
  armed identity and a dispatch deadline checked at the adapter's native gate.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable

from .models import ControlResult, PlaybackSnapshot, PlaybackStatus, SeekRequest, SpotifyAdapter

log = logging.getLogger(__name__)
ObservationRunner = Callable[[Callable[[], None]], "threading.Thread | None"]


def thread_runner(work: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=work, name="seek-observation", daemon=True)
    thread.start()
    return thread


def inline_runner(work: Callable[[], None]) -> None:
    """Deterministic test runner: observation completes before press() returns."""
    work()


class _Observation:
    def __init__(self, identity: tuple[object, ...] | None) -> None:
        self.identity = identity
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.result: ControlResult | None = None
        self.thread: threading.Thread | None = None

class ButtonController:
    def __init__(self, adapter: SpotifyAdapter, *, clock: Callable[[], float] = time.monotonic,
                 window_seconds: float = 2.0, debounce_seconds: float = 0.04,
                 on_observation: Callable[[ControlResult], None] | None = None,
                 observation_runner: ObservationRunner = thread_runner) -> None:
        if not (0 < window_seconds < float("inf") and 0 <= debounce_seconds < window_seconds):
            raise ValueError("Invalid button timing")
        self._adapter, self._clock = adapter, clock
        # _press_lock serializes adapter commands; _lock guards window state only
        # and is never held across adapter I/O, so observe() never waits on a press.
        self._press_lock = threading.RLock()
        self._lock = threading.RLock()
        self._window, self._debounce = window_seconds, debounce_seconds
        self._on_observation = on_observation
        self._runner = observation_runner
        self._armed: tuple[object, ...] | None = None
        self._armed_at = 0.0
        self._identity: tuple[object, ...] | None = None
        self._last_press: dict[str, float] = {}
        self._pending: _Observation | None = None
        self._active: set[_Observation] = set()
        self.last_observation: ControlResult | None = None
        self._closed = False

    def reset(self) -> None:
        with self._lock:
            self._reset()

    def _reset(self) -> None:
        self._armed = None
        self._armed_at = 0.0
        self._identity = None
        self._last_press.clear()
        self._supersede()

    def _supersede(self) -> None:
        if self._pending is not None:
            self._pending.cancel.set()
            self._pending = None

    def observe(self, snapshot: PlaybackSnapshot) -> None:
        with self._lock:
            self._observe(snapshot)

    def _observe(self, snapshot: PlaybackSnapshot) -> None:
        if snapshot.error == "snapshot_unstable":
            return  # an inconsistent read says nothing about identity; keep the window
        if snapshot.identity != self._identity or not snapshot.connected:
            self._armed = None
            self._last_press.clear()
            self._supersede()
        self._identity = snapshot.identity

    def press(self, button: str, *, at: float | None = None) -> ControlResult:
        """Handle one logical press. ``at`` is the physical press time (monotonic)."""
        with self._press_lock:
            with self._lock:
                if self._closed:
                    return ControlResult(button, False, "closed")
            now = self._clock()
            return self._press(button, now if at is None else min(at, now))

    def _press(self, button: str, at: float) -> ControlResult:
        if button not in {"up", "ok", "down"}:
            return ControlResult(button, False, "invalid_button")
        try:
            snapshot = self._adapter.snapshot()
            with self._lock:
                if snapshot.error == "snapshot_unstable":
                    return ControlResult(button, False, "snapshot_unstable",
                                         "Player state changed while being read; press again")
                self._observe(snapshot)
                if not snapshot.connected or snapshot.track is None:
                    self._reset()
                    return ControlResult(button, False, "not_connected")
                last = self._last_press.get(button)
                if last is not None and 0 <= at - last < self._debounce:
                    return ControlResult(button, False, "debounced")
                self._last_press[button] = at
                previous = (button == "up" and self._armed == snapshot.identity
                            and 0 <= self._clock() - self._armed_at <= self._window)
                armed, deadline = self._armed, self._armed_at + self._window
                if button != "ok":
                    self._armed = None
                self._supersede()
            if previous:
                return self._adapter.previous(expected_identity=armed, valid_until=deadline)
            if button == "ok":
                if snapshot.status == PlaybackStatus.PLAYING:
                    return self._adapter.pause()
                if snapshot.status in {PlaybackStatus.PAUSED, PlaybackStatus.STOPPED}:
                    return self._adapter.play()
                return ControlResult("play_pause", False, "not_supported")
            if button == "down":
                return self._adapter.next()
            return self._seek_zero(snapshot)
        except Exception as exc:
            self.reset()
            log.warning("Button operation failed (%s)", type(exc).__name__)
            return ControlResult(button, False, "adapter_failed", type(exc).__name__)

    def _seek_zero(self, snapshot: PlaybackSnapshot) -> ControlResult:
        request = self._adapter.request_seek(0, expected_identity=snapshot.identity)
        if not request.result.accepted or not request.result.ok:
            return request.result
        accepted_at = self._clock()
        observation = _Observation(snapshot.identity)
        with self._lock:
            if self._closed:
                return ControlResult(request.result.action, True, accepted=True, reason="superseded")
            self._armed, self._armed_at = snapshot.identity, accepted_at
            self._pending = observation
            self.last_observation = None
            self._active.add(observation)
        try:
            observation.thread = self._runner(lambda: self._observe_seek(request, observation))
        except Exception:
            with self._lock:
                if self._pending is observation:
                    self._pending = None
                    self._armed = None
                self._active.discard(observation)
            observation.done.set()
            raise
        return request.result

    def _observe_seek(self, request: SeekRequest, observation: _Observation) -> None:
        try:
            result = self._adapter.observe_seek(request, cancelled=observation.cancel.is_set)
        except Exception as exc:
            log.warning("Seek observation failed (%s)", type(exc).__name__)
            result = ControlResult(request.result.action, False, "adapter_failed",
                                   type(exc).__name__, accepted=True)
        with self._lock:
            current = self._pending is observation and not observation.cancel.is_set()
            if self._pending is observation:
                self._pending = None
            if current:
                if not result.ok and self._armed == observation.identity:
                    self._armed = None
                self.last_observation = result
            observation.result = result
        try:
            if current and self._on_observation is not None:
                self._on_observation(result)
        except Exception as exc:
            log.warning("Seek observation callback failed (%s)", type(exc).__name__)
        finally:
            with self._lock:
                self._active.discard(observation)
            observation.done.set()

    def wait_for_observations(self, timeout: float = 5.0) -> list[ControlResult]:
        """Block (bounded, real time) until pending seek observations finish."""
        end = time.perf_counter() + timeout
        with self._lock:
            active = list(self._active)
        for observation in active:
            observation.done.wait(max(0.0, end - time.perf_counter()))
        return [o.result for o in active if o.result is not None]

    def close(self, timeout: float = 3.0) -> None:
        with self._lock:
            self._closed = True
            self._reset()
            active = list(self._active)
        end = time.perf_counter() + timeout
        for observation in active:
            observation.cancel.set()
            observation.done.wait(max(0.0, end - time.perf_counter()))

class ButtonInputQueue:
    """FIFO worker: input is timestamped when read and never waits for a command.

    A long command delays execution but not input collection. Read timestamps
    preserve debounce and stale-input checks; they never bypass the controller's
    acceptance-based window or the adapter's dispatch deadline. Presses older
    than max_age_seconds are dropped instead of being replayed much later.
    """

    def __init__(self, controller: ButtonController, on_result: Callable[[ControlResult], None], *,
                 clock: Callable[[], float] = time.monotonic, max_pending: int = 16,
                 max_age_seconds: float = 3.0) -> None:
        if (type(max_pending) is not int or max_pending < 1
                or not 0 < max_age_seconds < float("inf")):
            raise ValueError("Invalid input queue limits")
        self._controller, self._on_result, self._clock = controller, on_result, clock
        self._max_age = max_age_seconds
        self._queue: queue.Queue[tuple[str, float]] = queue.Queue(max_pending)
        self._lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._work, name="button-input", daemon=True)
        self._thread.start()

    def submit(self, button: str, at: float | None = None) -> bool:
        with self._lock:
            if self._closed:
                return False
            try:
                self._queue.put_nowait((button, self._clock() if at is None else at))
                return True
            except queue.Full:
                return False

    def _work(self) -> None:
        while True:
            try:
                button, at = self._queue.get(timeout=0.05)
            except queue.Empty:
                with self._lock:
                    if self._closed:
                        return
                continue
            try:
                if self._clock() - at > self._max_age:
                    result = ControlResult(button, False, "input_stale",
                                           "Press waited too long behind earlier commands")
                else:
                    try:
                        result = self._controller.press(button, at=at)
                    except Exception as exc:
                        result = ControlResult(button, False, "adapter_failed", type(exc).__name__)
                try:
                    self._on_result(result)
                except Exception as exc:
                    log.warning("Button result callback failed (%s)", type(exc).__name__)
            finally:
                self._queue.task_done()

    def close(self, timeout: float = 10.0) -> bool:
        """Drain accepted input and stop, without blocking to enqueue a sentinel."""
        with self._lock:
            self._closed = True
        if threading.current_thread() is not self._thread:
            self._thread.join(max(0.0, timeout))
        return not self._thread.is_alive()
