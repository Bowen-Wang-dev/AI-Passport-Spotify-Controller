from dataclasses import dataclass, replace
from typing import Callable

import pytest

from passport_companion.models import PlaybackSnapshot, PlaybackStatus
from passport_companion.spotify import MAX_ARTWORK_BYTES, SpotifyUnavailable, WindowsSpotifyAdapter


@dataclass
class RawState:
    title: str = "Synthetic song"
    artist: str = "Invented artist"
    album: str = "Test album"
    status: int = 3
    position_ms: int = 20_000
    duration_ms: int = 180_000
    album_art: bytes = b""
    can_seek: bool = True
    can_skip_next: bool = True
    can_skip_prev: bool = True
    is_ad: bool = False


class Clock:
    now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Native:
    def __init__(self):
        self.raw = RawState()
        self.calls = []
        self.accepted = True
        self.effective = True
        self.raises = False
        self.read_raises = False
        self.callbacks: dict[str, Callable] = {}

    def start(self):
        pass

    def close(self):
        self.calls.append("close")

    def on_closed(self, cb):
        self.callbacks["closed"] = cb
        return 1

    def on_opened(self, cb):
        self.callbacks["opened"] = cb
        return 2

    def on_track_changed(self, cb):
        self.callbacks["track"] = cb
        return 3

    def latest_state(self):
        if self.read_raises:
            raise OSError("read failed")
        return self.raw

    @property
    def position_smooth_ms(self):
        return self.raw.position_ms

    def execute(self, name, **changes):
        self.calls.append(name)
        if self.raises:
            raise OSError("transport failed")
        if self.accepted and self.effective:
            self.raw = replace(self.raw, **changes)
        return self.accepted

    def play(self):
        return self.execute("play", status=3)

    def pause(self):
        return self.execute("pause", status=2)

    def next(self):
        return self.execute("next", title="Next synthetic song")

    def previous(self):
        return self.execute("previous", title="Previous synthetic song")

    def seek_ms(self, position):
        return self.execute(("seek_ms", position), position_ms=position)


@pytest.fixture
def setup():
    native, clock = Native(), Clock()
    adapter = WindowsSpotifyAdapter(native, clock=clock, sleep=clock.sleep,
                                    startup_timeout=0, confirmation_timeout=0.2)
    return native, clock, adapter


def test_maps_verified_binding_fields_and_caps(setup):
    native, _, adapter = setup
    state = adapter.snapshot()
    assert state.track.title == native.raw.title
    assert state.track.artist == native.raw.artist
    assert state.track.album == native.raw.album
    assert state.track.duration_ms == 180_000
    assert state.position_ms == 20_000
    assert state.status == PlaybackStatus.PLAYING
    assert state.capabilities.seek and state.capabilities.next
    assert state.capabilities.pause and not state.capabilities.play


def test_play_pause_next_previous_are_observed(setup):
    native, _, adapter = setup
    for control in (adapter.pause, adapter.play, adapter.next, adapter.previous):
        result = control()
        assert result.ok and result.accepted and result.observed and result.confirmed
        assert not result.pending and result.reason is None
    assert native.calls == ["pause", "play", "next", "previous"]


def test_seek_zero_is_observed_and_preserves_pause(setup):
    native, _, adapter = setup
    native.raw.status = 2
    result = adapter.seek(0)
    assert result.ok and result.accepted and result.observed and result.confirmed
    assert not result.pending and result.reason is None
    assert native.raw.position_ms == 0 and native.raw.status == 2
    assert native.calls == [("seek_ms", 0)]


def test_seek_acceptance_succeeds_without_observation(setup):
    native, _, adapter = setup
    native.effective = False
    result = adapter.seek(0)
    assert result.ok and result.accepted
    assert not result.observed and not result.confirmed and not result.pending
    assert result.error is None and result.reason == "confirmation_timeout"
    assert result.state == "accepted_unconfirmed"
    assert adapter.pause().error == "confirmation_timeout"
    assert adapter.next().error == "confirmation_timeout"


def test_track_callback_or_duration_change_alone_cannot_confirm_skip(setup):
    native, _, adapter = setup

    def only_callback():
        native.callbacks["track"](None, None)
        native.raw.duration_ms += 100
        return True

    native.next = only_callback
    assert adapter.next().error == "confirmation_timeout"


def test_transient_metadata_cannot_confirm_skip(setup):
    native, clock, adapter = setup
    original = native.raw
    sleep = clock.sleep

    def transient_next():
        native.raw = replace(original, title="Transient candidate")
        return True

    def updated_sleep(seconds):
        sleep(seconds)
        native.raw = original

    native.next = transient_next
    adapter._sleep = updated_sleep
    assert adapter.next().error == "confirmation_timeout"


def test_native_false_and_exception(setup):
    native, _, adapter = setup
    native.accepted = False
    result = adapter.seek(0)
    assert result.error == "operation_rejected"
    assert not result.ok and not result.accepted and not result.pending
    native.raises = True
    assert adapter.next().error == "call_failed"


def test_missing_track_cannot_control(setup):
    native, _, adapter = setup
    native.raw.title = ""
    assert not adapter.snapshot().connected
    assert adapter.play().error == "not_connected"
    assert not native.calls


def test_ad_and_capability_unavailable(setup):
    native, _, adapter = setup
    native.raw.is_ad = True
    assert adapter.snapshot().status == PlaybackStatus.AD
    assert adapter.seek(0).error == "not_supported"
    assert adapter.next().error == "not_supported"
    native.raw.is_ad = False
    native.raw.can_seek = False
    assert adapter.seek(0).error == "not_supported"


@pytest.mark.parametrize("value", [-1, 999_999, True, 1.5])
def test_invalid_seek_never_dispatches(setup, value):
    native, _, adapter = setup
    assert adapter.seek(value).error == "invalid_position"
    assert not native.calls


def test_clamps_position_unknown_duration_and_art_limit(setup):
    native, _, adapter = setup
    native.raw.position_ms = 999_999
    assert adapter.snapshot().position_ms == 180_000
    native.raw.duration_ms = 0
    assert adapter.snapshot().track.duration_ms is None
    native.raw.position_ms = -10
    native.raw.album_art = b"x" * (MAX_ARTWORK_BYTES + 1)
    s = adapter.snapshot()
    assert s.position_ms == 0 and not s.artwork


def test_native_connection_and_track_callbacks_change_identity(setup):
    native, _, adapter = setup
    initial = adapter.snapshot()
    native.callbacks["track"](None, None)
    assert adapter.snapshot().identity != initial.identity
    native.callbacks["closed"]()
    assert not adapter.snapshot().connected
    native.callbacks["opened"]()
    assert adapter.snapshot().connection_id != initial.connection_id


def test_failure_read_and_idempotent_close(setup):
    native, _, adapter = setup
    initial = adapter.snapshot()
    native.read_raises = True
    assert adapter.snapshot().error == "state_read_failed"
    native.read_raises = False
    assert adapter.snapshot().connected
    assert adapter.snapshot().connection_id != initial.connection_id
    adapter.close()
    adapter.close()
    assert native.calls.count("close") == 1
    assert not adapter.snapshot().connected


def test_paused_seek_unexpected_resume_is_failure_and_restored(setup):
    native, _, adapter = setup
    native.raw.status = 2
    native.seek_ms = lambda position: native.execute(("seek_ms", position), position_ms=0, status=3)
    result = adapter.seek(0)
    assert result.error == "pause_not_preserved"
    assert native.raw.status == 2
    assert "play" not in native.calls


def test_start_failure_cleans_up(setup):
    native, clock, _ = setup
    native.start = lambda: (_ for _ in ()).throw(OSError())
    with pytest.raises(SpotifyUnavailable):
        WindowsSpotifyAdapter(native, clock=clock, sleep=clock.sleep, startup_timeout=0)
    assert "close" in native.calls


def test_request_seek_returns_acceptance_without_waiting(setup):
    native, clock, adapter = setup
    native.effective = False
    request = adapter.request_seek(0)
    assert request.result.ok and request.result.accepted and request.result.pending
    assert not request.result.observed and not request.result.confirmed
    assert request.result.state == "pending"
    assert request.before.identity == adapter.snapshot().identity
    assert request.dispatched_at == clock.now == 0
    assert native.calls == [("seek_ms", 0)]


def test_observing_rejected_seek_does_not_read_or_dispatch(setup):
    native, _, adapter = setup
    native.accepted = False
    request = adapter.request_seek(0)
    adapter.snapshot = lambda: pytest.fail("rejected requests need no observation")
    assert adapter.observe_seek(request) is request.result
    assert native.calls == [("seek_ms", 0)]


@pytest.mark.parametrize("status", [2, 3])
def test_unchanged_zero_even_with_callback_is_unconfirmed(setup, status):
    native, clock, adapter = setup
    native.raw = replace(native.raw, status=status, position_ms=0)
    request = adapter.request_seek(0)
    clock.sleep(0.01)
    adapter._on_state_changed(native.raw)
    result = adapter.observe_seek(request)
    assert result.ok and result.accepted and not result.observed and not result.pending
    assert result.reason == "confirmation_timeout" and result.error is None
    assert native.calls == [("seek_ms", 0)]


@pytest.mark.parametrize("received", [None, 0.5, 2.0])
def test_changed_timeline_with_missing_stale_or_future_timestamp_is_unconfirmed(setup, received):
    native, clock, adapter = setup
    native.effective = False
    clock.sleep(1)
    request = adapter.request_seek(0)
    adapter.snapshot = lambda: replace(request.before, timeline_position_ms=0,
                                       timeline_received_at=received, timeline_source="callback_receipt")
    result = adapter.observe_seek(request)
    assert result.ok and not result.observed and result.reason == "confirmation_timeout"


def test_smooth_position_alone_cannot_prove_seek(setup):
    native, _, adapter = setup
    native.effective = False
    request = adapter.request_seek(0)
    adapter.snapshot = lambda: replace(request.before, position_ms=0)
    result = adapter.observe_seek(request)
    assert result.ok and not result.observed and result.reason == "confirmation_timeout"


def test_valid_sample_reverting_to_original_zero_cannot_stay_latched(setup):
    native, clock, adapter = setup
    native.raw.position_ms = 0
    request = adapter.request_seek(0)
    native.raw.position_ms = 25
    sleep = clock.sleep

    def revert(seconds):
        sleep(seconds)
        if clock.now >= 0.1:
            native.raw.position_ms = 0

    adapter._sleep = revert
    result = adapter.observe_seek(request)
    assert result.ok and not result.observed and result.reason == "confirmation_timeout"


def test_synchronous_native_callback_is_post_dispatch_evidence(setup):
    native, clock, adapter = setup

    def seek(position):
        accepted = native.execute(("seek_ms", position), position_ms=position)
        adapter._on_state_changed(native.raw)
        clock.sleep(0.025)
        return accepted

    native.seek_ms = seek
    request = adapter.request_seek(0)
    assert request.dispatched_at == 0
    result = adapter.observe_seek(request)
    assert result.ok and result.observed and not result.pending


def test_native_dispatch_time_consumes_observation_budget(setup):
    native, clock, adapter = setup

    def slow_seek(position):
        accepted = native.execute(("seek_ms", position), position_ms=position)
        clock.sleep(0.2)
        return accepted

    native.seek_ms = slow_seek
    request = adapter.request_seek(0)
    adapter.snapshot = lambda: pytest.fail("expired observation must not poll")
    result = adapter.observe_seek(request)
    assert result.ok and not result.observed and result.reason == "confirmation_timeout"
    assert clock.now == 0.2


def test_delayed_observation_has_no_new_timeout_budget(setup):
    _, clock, adapter = setup
    request = adapter.request_seek(0)
    clock.sleep(0.15)
    result = adapter.observe_seek(request)
    assert result.ok and not result.observed and result.reason == "confirmation_timeout"
    assert clock.now == 0.2


def test_slow_snapshot_cannot_confirm_past_deadline(setup):
    _, clock, adapter = setup
    request = adapter.request_seek(0)
    snapshot = adapter.snapshot

    def slow_snapshot():
        clock.sleep(0.04)
        return snapshot()

    adapter.snapshot = slow_snapshot
    result = adapter.observe_seek(request)
    assert result.ok and not result.observed and result.reason == "confirmation_timeout"
    assert clock.now < 0.25


@pytest.mark.parametrize("timing", ["before", "during_read", "during_wait"])
def test_seek_observation_cancellation_is_bounded_and_unconfirmed(setup, timing):
    native, clock, adapter = setup
    request = adapter.request_seek(0)
    cancelled = timing == "before"
    snapshot = adapter.snapshot
    sleep = clock.sleep

    def read():
        nonlocal cancelled
        state = snapshot()
        if timing == "during_read":
            cancelled = True
        return state

    def wait(seconds):
        nonlocal cancelled
        sleep(seconds)
        cancelled = True

    adapter.snapshot = read
    adapter._sleep = wait
    result = adapter.observe_seek(request, cancelled=lambda: cancelled)
    assert result.ok and result.accepted and not result.observed and not result.pending
    assert result.error is None and result.reason == "superseded"
    assert clock.now <= 0.05
    assert native.calls == [("seek_ms", 0)]


@pytest.mark.parametrize("change, error", [
    ("closed", "disconnected"), ("opened", "disconnected"),
    ("track", "track_changed"), ("metadata", "track_changed"),
    ("paused", "playback_state_changed"), ("stopped", "playback_state_changed"),
])
def test_explicit_seek_state_failures_remain_failures(setup, change, error):
    native, _, adapter = setup
    request = adapter.request_seek(0)
    if change in native.callbacks:
        native.callbacks[change]()
    elif change == "metadata":
        native.raw.title = "Other song"
    else:
        native.raw.status = 2 if change == "paused" else 1
    result = adapter.observe_seek(request)
    assert not result.ok and result.accepted and not result.observed and not result.pending
    assert result.error == error and result.reason is None
    assert native.calls == [("seek_ms", 0)]


def test_unstable_observation_is_accepted_unconfirmed(setup):
    native, clock, adapter = setup
    request = adapter.request_seek(0)
    adapter.snapshot = lambda: PlaybackSnapshot(error="snapshot_unstable")
    result = adapter.observe_seek(request)
    assert result.ok and result.accepted and not result.observed and not result.pending
    assert result.reason == "snapshot_unstable" and result.error is None
    assert clock.now == 0.2
    assert native.calls == [("seek_ms", 0)]


def test_read_failure_after_acceptance_remains_disconnection(setup):
    native, _, adapter = setup
    request = adapter.request_seek(0)
    native.read_raises = True
    result = adapter.observe_seek(request)
    assert not result.ok and result.accepted and result.error == "disconnected"


def test_pause_restoration_is_bounded_by_original_deadline(setup):
    native, clock, adapter = setup
    native.raw.status = 2
    native.seek_ms = lambda position: native.execute(("seek_ms", position), position_ms=0, status=3)
    request = adapter.request_seek(0)
    native.effective = False
    clock.sleep(0.1)
    result = adapter.observe_seek(request)
    assert not result.ok and result.accepted and result.error == "pause_not_preserved"
    assert clock.now == 0.2
    assert native.calls == [("seek_ms", 0), "pause"]


def test_known_pause_failure_survives_cancellation_without_restoration(setup):
    native, _, adapter = setup
    native.raw.status = 2
    native.seek_ms = lambda position: native.execute(("seek_ms", position), position_ms=0, status=3)
    request = adapter.request_seek(0)
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= 3

    result = adapter.observe_seek(request, cancelled=cancelled)
    assert not result.ok and result.error == "pause_not_preserved"
    assert "superseded" in result.detail
    assert native.calls == [("seek_ms", 0)]


def test_pause_restoration_never_controls_changed_track(setup):
    native, _, adapter = setup
    native.raw.status = 2
    native.seek_ms = lambda position: native.execute(("seek_ms", position), position_ms=0, status=3)
    request = adapter.request_seek(0)
    restore = adapter._restore_seek_pause

    def change_track(receipt, cancelled):
        native.raw.title = "New track"
        return restore(receipt, cancelled)

    adapter._restore_seek_pause = change_track
    result = adapter.observe_seek(request)
    assert not result.ok and result.error == "pause_not_preserved"
    assert "state_changed" in result.detail
    assert native.calls == [("seek_ms", 0)]


@pytest.mark.parametrize("refusal", ["refused", "raised"])
def test_pause_restoration_refusal_preserves_seek_failure(setup, refusal):
    native, _, adapter = setup
    native.raw.status = 2
    native.seek_ms = lambda position: native.execute(("seek_ms", position), position_ms=0, status=3)
    request = adapter.request_seek(0)
    native.accepted = False
    native.raises = refusal == "raised"
    result = adapter.observe_seek(request)
    assert not result.ok and result.accepted and result.error == "pause_not_preserved"
    assert native.calls == [("seek_ms", 0), "pause"]


def test_seek_generation_gate_rechecks_capability(setup):
    native, _, adapter = setup
    snapshot = adapter.snapshot
    changed = False

    def read():
        nonlocal changed
        state = snapshot()
        if not changed:
            changed = True
            native.raw.can_seek = False
            adapter._on_state_changed(native.raw)
        return state

    adapter.snapshot = read
    result = adapter.request_seek(0).result
    assert not result.ok and not result.accepted and result.error == "not_supported"
    assert not native.calls


def test_seek_identity_gate_rejects_callback_after_preflight(setup):
    native, _, adapter = setup
    snapshot = adapter.snapshot

    def read():
        state = snapshot()
        native.callbacks["track"]()
        return state

    adapter.snapshot = read
    result = adapter.request_seek(0).result
    assert not result.ok and not result.accepted and result.error == "state_changed"
    assert not native.calls


def test_seek_expected_identity_is_checked_before_dispatch(setup):
    native, _, adapter = setup
    expected = adapter.snapshot().identity
    native.callbacks["track"]()
    result = adapter.request_seek(0, expected_identity=expected).result
    assert not result.ok and not result.accepted and result.error == "state_changed"
    assert not native.calls


@pytest.mark.parametrize("expire_during_read", [False, True])
def test_previous_deadline_rejects_just_late_dispatch_without_grace(setup, expire_during_read):
    native, clock, adapter = setup
    snapshot = adapter.snapshot

    def read():
        state = snapshot()
        clock.sleep(0.100001)
        return state

    if expire_during_read:
        adapter.snapshot = read
    else:
        clock.sleep(0.100001)
    result = adapter.previous(valid_until=0.1)
    assert not result.ok and not result.accepted and result.error == "window_expired"
    assert native.calls == []


def test_previous_deadline_allows_exact_inclusive_boundary(setup):
    native, clock, adapter = setup
    clock.sleep(0.1)
    result = adapter.previous(valid_until=0.1)
    assert result.ok and result.accepted and result.observed and result.confirmed
    assert native.calls == ["previous"]
