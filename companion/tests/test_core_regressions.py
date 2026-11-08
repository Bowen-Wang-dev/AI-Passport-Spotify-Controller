"""R1–R3 defect regressions: original fictional metadata, no Windows I/O."""
from dataclasses import replace
from threading import Event, Thread

import pytest

from passport_companion.buttons import ButtonController, inline_runner
from passport_companion.spotify import WindowsSpotifyAdapter
from test_spotify import Clock, Native


def make_player(timeout=2.0):
    native, clock = Native(), Clock()
    player = WindowsSpotifyAdapter(native, clock=clock, sleep=clock.sleep,
                                   startup_timeout=0, confirmation_timeout=timeout)
    return native, clock, player


@pytest.mark.parametrize("status", [2, 3])
@pytest.mark.parametrize("position", [0, 100, 400, 501])
def test_r1_unchanged_near_zero_stays_unconfirmed_but_acceptance_arms(status, position):
    native, clock, player = make_player(timeout=.2)
    buttons = ButtonController(player, clock=clock, observation_runner=inline_runner)
    try:
        native.raw.status, native.raw.position_ms, native.effective = status, position, False
        result = buttons.press("up")
        assert result.ok and result.accepted and not result.confirmed
        observed = buttons.last_observation
        assert observed.ok and observed.accepted and not observed.confirmed
        assert observed.reason == "confirmation_timeout"
        clock.sleep(.1)
        buttons.press("up")
        assert "previous" in native.calls
    finally:
        buttons.close()
        player.close()


@pytest.mark.parametrize("status", [2, 3])
@pytest.mark.parametrize("delay", [0.0, .3, .7, 1.5])
def test_r1_delayed_seek_uses_fresh_timeline_not_dispatch_elapsed(status, delay):
    native, clock, player = make_player()
    native.raw.status, native.raw.position_ms = status, 30_000
    requested = [False]
    original_sleep = clock.sleep

    def apply():
        if requested[0] and clock.now >= delay:
            native.raw.position_ms = 0

    def seek(position):
        native.calls.append(("seek_ms", position))
        requested[0] = True
        apply()
        return True

    def sleep(seconds):
        original_sleep(seconds)
        apply()

    native.seek_ms, player._sleep = seek, sleep
    try:
        result = player.seek(0)
        assert result.ok and result.accepted and result.confirmed
        assert native.raw.status == status
    finally:
        player.close()


def test_r1_fresh_zero_can_be_followed_by_advancing_timeline_samples():
    native, clock, player = make_player()
    requested = [False]

    def seek(position):
        native.calls.append(("seek_ms", position))
        requested[0] = True
        native.raw.position_ms = 0
        return True

    def sleep(seconds):
        clock.sleep(seconds)
        if requested[0]:
            native.raw.position_ms = int(clock.now * 1000)

    native.seek_ms, player._sleep = seek, sleep
    try:
        assert player.seek(0).ok
    finally:
        player.close()


def test_r1_fractional_clock_deadline_terminates_without_tiny_sleep_spin():
    native, clock, player = make_player()
    clock.now = 2.1
    native.effective = False
    sleeps = [0]

    def bounded_sleep(seconds):
        sleeps[0] += 1
        assert sleeps[0] < 100, "Confirmation deadline failed to advance"
        clock.sleep(seconds)

    player._sleep = bounded_sleep
    try:
        result = player.seek(0)
        assert result.ok and result.reason == "confirmation_timeout" and result.accepted
    finally:
        player.close()


def test_r1_native_rejection_is_distinct_from_unconfirmed_dispatch():
    native, _, player = make_player()
    try:
        native.accepted = False
        rejected = player.seek(0)
        assert not rejected.ok and not rejected.accepted and not rejected.confirmed
        native.accepted, native.effective = True, False
        pending = player.seek(0)
        assert pending.ok and pending.accepted and not pending.confirmed
        assert pending.reason == "confirmation_timeout"
    finally:
        player.close()


def test_r2_second_up_identity_reaches_adapter_dispatch():
    native, clock, player = make_player()
    buttons = ButtonController(player, clock=clock, observation_runner=inline_runner)
    try:
        assert buttons.press("up").ok
        clock.sleep(.1)
        previous = player.previous

        def changed(**preconditions):
            native.raw = replace(native.raw, title="Changed fictional track", position_ms=9000)
            native.callbacks["track"](None, native.raw)
            return previous(**preconditions)

        player.previous = changed
        result = buttons.press("up")
        assert not result.ok and result.error == "state_changed"
        assert "previous" not in native.calls
    finally:
        player.close()


def test_r2_callback_thread_between_preflight_and_dispatch_blocks_previous():
    native, _, player = make_player()
    changed, proceed = Event(), Event()
    original_snapshot = player.snapshot
    identity = original_snapshot().identity
    first = [True]

    def snapshot_then_callback():
        state = original_snapshot()
        if first[0]:
            first[0] = False
            changed.set()
            assert proceed.wait(2), "callback thread deadlocked"
        return state

    def callback():
        assert changed.wait(2)
        native.raw = replace(native.raw, title="Threaded fictional change")
        native.callbacks["track"](None, native.raw)
        proceed.set()

    player.snapshot = snapshot_then_callback
    thread = Thread(target=callback)
    thread.start()
    try:
        result = player.previous(expected_identity=identity)
        assert not result.ok and result.error == "state_changed"
        assert "previous" not in native.calls
    finally:
        proceed.set()
        thread.join(2)
        player.close()
    assert not thread.is_alive()


def test_r2_button_thread_and_track_callback_thread_do_not_skip_or_deadlock():
    native, clock, player = make_player()
    buttons = ButtonController(player, clock=clock, observation_runner=inline_runner)
    assert buttons.press("up").ok
    clock.sleep(.1)
    ready, changed = Event(), Event()
    previous = player.previous
    results, errors = [], []

    def guarded_previous(**preconditions):
        ready.set()
        assert changed.wait(2)
        return previous(**preconditions)

    def press():
        try:
            results.append(buttons.press("up"))
        except Exception as exc:
            errors.append(exc)

    def callback():
        try:
            assert ready.wait(2)
            native.raw = replace(native.raw, title="Concurrent fictional track")
            native.callbacks["track"](None, native.raw)
        except Exception as exc:
            errors.append(exc)
        finally:
            changed.set()

    player.previous = guarded_previous
    workers = [Thread(target=press), Thread(target=callback)]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(2)
        assert not any(worker.is_alive() for worker in workers)
        assert not errors and len(results) == 1
        assert not results[0].ok and results[0].error == "state_changed"
        assert "previous" not in native.calls
    finally:
        changed.set()
        for worker in workers:
            worker.join(2)
        player.close()


def test_r2_second_up_expiring_during_preflight_cannot_dispatch():
    native, clock, player = make_player()
    buttons = ButtonController(player, clock=clock, observation_runner=inline_runner)
    try:
        assert buttons.press("up").ok
        clock.sleep(buttons._armed_at + 1.9 - clock.now)
        previous = player.previous

        def delayed(**preconditions):
            clock.sleep(.2)
            return previous(**preconditions)

        player.previous = delayed
        result = buttons.press("up")
        assert not result.ok and result.error == "window_expired"
        assert "previous" not in native.calls
    finally:
        player.close()


@pytest.mark.parametrize("event", ["closed", "track"])
def test_r3_callback_during_snapshot_never_publishes_old_data(event):
    native, _, player = make_player()
    player.snapshot()
    read = native.latest_state
    once = [True]

    def interrupted():
        raw = read()
        if once[0]:
            once[0] = False
            if event == "track":
                native.raw = replace(raw, title="New consistent fiction", position_ms=90_000)
                native.callbacks[event](raw, native.raw)
            else:
                native.callbacks[event]()
        return raw

    native.latest_state = interrupted
    try:
        state = player.snapshot()
        if event == "closed":
            assert not state.connected
        else:
            assert not state.connected or (state.track.title == "New consistent fiction" and state.position_ms == 90_000)
    finally:
        player.close()


def test_r3_changed_metadata_without_callback_is_not_combined_with_new_position():
    native, _, player = make_player()
    read = native.latest_state
    once = [True]

    def changed():
        raw = read()
        if once[0]:
            once[0] = False
            native.raw = replace(raw, title="New unpublished fiction", position_ms=90_000)
        return raw

    native.latest_state = changed
    try:
        state = player.snapshot()
        assert not state.connected or (state.track.title == "New unpublished fiction" and state.position_ms == 90_000)
    finally:
        player.close()


def test_r3_continuous_track_callbacks_have_a_bounded_unavailable_fallback():
    native, _, player = make_player()
    read = native.latest_state

    def unstable():
        raw = read()
        native.callbacks["track"](raw, raw)
        return raw

    native.latest_state = unstable
    try:
        state = player.snapshot()
        assert not state.connected and state.error == "snapshot_unstable"
    finally:
        player.close()
