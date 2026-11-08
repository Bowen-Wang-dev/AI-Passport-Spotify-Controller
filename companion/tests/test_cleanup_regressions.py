"""R5 cleanup failures are injected into Mock only, never actual playback."""
import os
from dataclasses import replace
from unittest.mock import patch

import pytest

from passport_companion.mock import MockSpotifyAdapter
from passport_companion.models import PlaybackStatus
import test_windows_integration as integration


def test_r5_existing_failure_retains_primary_error_and_restores_playing():
    player = MockSpotifyAdapter()
    player.fail.add("seek")
    seek = player.seek

    def partial_failure(position, **preconditions):
        result = seek(position, **preconditions)
        player.state = replace(player.state, position_ms=5000)
        return result

    player.seek = partial_failure
    with patch.dict(os.environ, {"PASSPORT_RUN_CONTROLS": "1"}):
        with pytest.raises(AssertionError, match="Must start away from zero") as error:
            integration.test_actual_transport_and_up_state_machine(player)
    assert player.snapshot().status == PlaybackStatus.PLAYING
    assert any(action == "play" for action, _ in player.calls)
    assert any("restore" in note.lower() for note in error.value.__notes__)


def test_r5_cleanup_raise_does_not_skip_state_restoration_or_mask_primary():
    player = MockSpotifyAdapter()
    with pytest.raises(RuntimeError, match="primary failure") as error:
        with integration.preserve_playback(player):
            player.pause()
            player.state = replace(player.state, position_ms=5000)
            player.seek = lambda *a, **kw: (_ for _ in ()).throw(OSError("restore fault"))
            raise RuntimeError("primary failure")
    assert player.snapshot().status == PlaybackStatus.PLAYING
    assert error.value.__notes__


def test_r5_without_primary_cleanup_failure_reports_after_all_attempts():
    player = MockSpotifyAdapter()
    with pytest.raises(AssertionError, match="restore"):
        with integration.preserve_playback(player):
            player.pause()
            player.state = replace(player.state, position_ms=5000)
            player.fail.add("seek")
    assert player.snapshot().status == PlaybackStatus.PLAYING


def test_r5_different_track_is_not_seeked_to_original_position():
    player = MockSpotifyAdapter()
    with pytest.raises(AssertionError, match="track"):
        with integration.preserve_playback(player):
            player.next()
            player.pause()
    assert player.snapshot().status == PlaybackStatus.PLAYING
    assert not any(action == "seek" for action, _ in player.calls)


def test_r5_original_paused_restored_even_if_position_restore_fails():
    player = MockSpotifyAdapter()
    player.pause()
    with pytest.raises(AssertionError, match="restore"):
        with integration.preserve_playback(player):
            player.play()
            player.state = replace(player.state, position_ms=5000)
            player.fail.add("seek")
    assert player.snapshot().status == PlaybackStatus.PAUSED


def test_r5_disconnected_cleanup_preserves_original_error():
    player = MockSpotifyAdapter()
    with pytest.raises(ValueError, match="primary") as error:
        with integration.preserve_playback(player):
            player.close()
            raise ValueError("primary")
    assert error.value.__notes__
