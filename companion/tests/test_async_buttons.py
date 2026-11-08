from dataclasses import replace
from threading import Event

import pytest

from passport_companion.buttons import ButtonController, ButtonInputQueue, inline_runner
from passport_companion.mock import MockSpotifyAdapter
from passport_companion.models import ControlResult, PlaybackStatus
from test_buttons import Clock


class DeferredRunner:
    def __init__(self):
        self.work = []

    def __call__(self, work):
        self.work.append(work)

    def finish(self):
        while self.work:
            self.work.pop(0)()


@pytest.mark.parametrize("status", [PlaybackStatus.PLAYING, PlaybackStatus.PAUSED])
def test_accepted_seek_arms_before_any_observation(status):
    clock, runner = Clock(), DeferredRunner()
    player = MockSpotifyAdapter(clock=clock)
    player.state = replace(player.state, status=status)
    buttons = ButtonController(player, clock=clock, observation_runner=runner)
    try:
        result = buttons.press("up")
        assert result.ok and result.accepted and result.pending and not result.observed
        assert buttons.last_observation is None
        assert player.state.status == status
        clock.advance(.1)
        assert buttons.press("up").action == "previous"
        assert [action for action, _ in player.calls] == ["seek_zero", "previous"]
    finally:
        runner.finish()
        buttons.close()


def test_missing_evidence_does_not_disarm_or_claim_observed():
    clock = Clock()
    player = MockSpotifyAdapter(clock=clock)
    player.observe_seek = lambda request, **kwargs: ControlResult(
        "seek_zero", True, accepted=True, reason="confirmation_timeout")
    buttons = ButtonController(player, clock=clock, observation_runner=inline_runner)
    try:
        assert buttons.press("up").pending
        observed = buttons.last_observation
        assert observed.state == "accepted_unconfirmed" and not observed.observed
        clock.advance(.1)
        assert buttons.press("up").action == "previous"
    finally:
        buttons.close()


def test_observation_does_not_restart_the_acceptance_window():
    clock, runner = Clock(), DeferredRunner()
    player = MockSpotifyAdapter(clock=clock)
    buttons = ButtonController(player, clock=clock, observation_runner=runner)
    try:
        assert buttons.press("up").accepted
        clock.advance(1.9)
        runner.finish()
        assert buttons.last_observation.observed
        clock.advance(.101)
        assert buttons.press("up").action == "seek_zero"
    finally:
        runner.finish()
        buttons.close()


def test_background_failure_disarms_only_its_own_request():
    clock, runner = Clock(), DeferredRunner()
    player = MockSpotifyAdapter(clock=clock)
    player.observe_seek = lambda request, **kwargs: ControlResult(
        "seek_zero", False, "state_changed", accepted=True)
    buttons = ButtonController(player, clock=clock, observation_runner=runner)
    try:
        buttons.press("up")
        runner.finish()
        assert buttons.last_observation.error == "state_changed"
        clock.advance(.1)
        assert buttons.press("up").action == "seek_zero"
        old = runner.work.pop()
        clock.advance(2.1)
        assert buttons.press("up").action == "seek_zero"
        old()
        assert buttons.last_observation is None
        clock.advance(.1)
        assert buttons.press("up").action == "previous"
    finally:
        runner.finish()
        buttons.close()


def test_observation_is_cancellable_and_close_rejects_new_input():
    started, stopped = Event(), Event()
    player = MockSpotifyAdapter()

    def observe(request, *, cancelled):
        started.set()
        while not cancelled():
            stopped.wait(.005)
        stopped.set()
        return ControlResult("seek_zero", True, accepted=True, reason="superseded")

    player.observe_seek = observe
    buttons = ButtonController(player)
    assert buttons.press("up").pending
    assert started.wait(1)
    buttons.close(timeout=1)
    assert stopped.is_set()
    assert not buttons._active
    assert buttons.press("up").error == "closed"


def test_reporting_exception_does_not_leak_observation():
    player = MockSpotifyAdapter()

    def report(result):
        raise OSError("Synthetic output failure")

    buttons = ButtonController(player, on_observation=report)
    try:
        assert buttons.press("up").accepted
        buttons.wait_for_observations(1)
        assert not buttons._active
        assert buttons.last_observation.observed
    finally:
        buttons.close()


def test_input_queue_full_close_is_bounded_and_drains_in_order():
    entered, release = Event(), Event()
    calls, results = [], []

    class Controller:
        def press(self, button, *, at):
            calls.append(button)
            entered.set()
            assert release.wait(2)
            return ControlResult(button, True)

    worker = ButtonInputQueue(Controller(), results.append, max_pending=1)
    try:
        assert worker.submit("up")
        assert entered.wait(1)
        assert worker.submit("down")
        assert not worker.submit("ok")
        assert not worker.close(timeout=.01)
        assert not worker.submit("up")
    finally:
        release.set()
        assert worker.close(timeout=2)
    assert calls == ["up", "down"]
    assert [result.action for result in results] == calls


def test_input_queue_stale_input_and_report_failure_do_not_kill_worker():
    results = []
    clock = Clock()
    player = MockSpotifyAdapter(clock=clock)
    buttons = ButtonController(player, clock=clock, observation_runner=inline_runner)

    def report(result):
        results.append(result)
        if len(results) == 1:
            raise OSError("Synthetic output failure")

    worker = ButtonInputQueue(buttons, report, clock=clock)
    try:
        assert worker.submit("up", at=clock() - 4)
        assert worker.submit("ok")
        assert worker.close(timeout=1)
        assert results[0].error == "input_stale"
        assert results[1].ok
        assert player.calls == [("pause", None)]
    finally:
        worker.close(timeout=1)
        buttons.close()


@pytest.mark.parametrize("kwargs", [{"max_pending": 0}, {"max_pending": -1},
                                   {"max_age_seconds": 0}, {"max_age_seconds": float("nan")}])
def test_invalid_input_queue_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        ButtonInputQueue(None, lambda result: None, **kwargs)
