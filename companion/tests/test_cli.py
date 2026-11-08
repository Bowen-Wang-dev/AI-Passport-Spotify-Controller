import json

import pytest

from passport_companion.cli import main
from passport_companion.mock import MockSpotifyAdapter
from passport_companion.models import ControlResult
from passport_companion.spotify import SpotifyUnavailable


def test_mock_status_is_offline_and_structured(capsys):
    assert main(["--mock", "--json", "status"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["title"] == "Fictional Sunrise"
    assert view["lyrics"]["status"] == "disabled"
    assert view["duration_ms"] == 180_000


def test_mock_up_double_in_one_process(capsys):
    assert main(["--mock", "--json", "press", "up", "up"]) == 0
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert [r["action"] for r in rows] == ["seek_zero", "previous"]
    assert all(row["ok"] for row in rows)


def test_observe_emits_a_separate_truthful_result(capsys):
    assert main(["--mock", "--json", "press", "up", "--observe"]) == 0
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert len(rows) == 2
    assert rows[0]["accepted"] and rows[0]["pending"] and not rows[0]["observed"]
    assert rows[1]["event"] == "seek_observation" and rows[1]["observed"]


@pytest.mark.parametrize("failure", [False, True])
def test_observe_distinguishes_missing_evidence_from_real_failure(monkeypatch, capsys, failure):
    player = MockSpotifyAdapter()
    player.observe_seek = lambda request, **kwargs: (
        ControlResult("seek_zero", False, "state_changed", accepted=True) if failure else
        ControlResult("seek_zero", True, accepted=True, reason="confirmation_timeout"))
    monkeypatch.setattr("passport_companion.cli.MockSpotifyAdapter", lambda: player)
    assert main(["--mock", "--json", "press", "up", "--observe"]) == int(failure)
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert rows[-1]["event"] == "seek_observation"
    assert rows[-1]["accepted"] and not rows[-1]["observed"]
    assert rows[-1]["error"] == ("state_changed" if failure else None)
    assert rows[-1]["reason"] == (None if failure else "confirmation_timeout")


def test_human_output_does_not_claim_acceptance_is_observation(capsys):
    assert main(["--mock", "press", "up", "--observe"]) == 0
    output = capsys.readouterr().out
    assert "ACCEPTED (observation pending)" in output
    assert "OBSERVED" in output and "SUCCESS" not in output


def test_bounded_watch_and_doctor(capsys):
    assert main(["--mock", "--json", "watch", "--count", "2", "--interval", "0.05"]) == 0
    assert json.loads(capsys.readouterr().out)["connected"]
    assert main(["--mock", "--json", "doctor"]) == 0
    doctor = json.loads(capsys.readouterr().out)
    assert doctor["mock"] and doctor["versions"]["companion"] == "0.1.0"
    assert "title" not in doctor


def test_unavailable_returns_failure_without_traceback(monkeypatch, capsys):
    def unavailable():
        raise SpotifyUnavailable("DLL unavailable")

    monkeypatch.setattr("passport_companion.cli.WindowsSpotifyAdapter", unavailable)
    assert main(["--json", "status"]) == 1
    assert json.loads(capsys.readouterr().out)["fatal"] == "DLL unavailable"


@pytest.mark.parametrize("option,value", [("--interval", "nan"), ("--interval", "inf"),
                                         ("--interval", "0"), ("--count", "0")])
def test_invalid_watch_arguments(option, value):
    with pytest.raises(SystemExit) as exc:
        main(["--mock", "watch", option, value])
    assert exc.value.code == 2


def test_noninteractive_terminal_rejected(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["--mock", "--json", "watch", "--interactive"]) == 2
    assert "Windows terminal" in json.loads(capsys.readouterr().out)["fatal"]
