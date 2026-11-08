"""Opt-in actual Spotify tests. Never infer a real pass from Mock tests."""
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from passport_companion.buttons import ButtonController
from passport_companion.models import PlaybackSnapshot, PlaybackStatus, SpotifyAdapter
from passport_companion.spotify import WindowsSpotifyAdapter

pytestmark = pytest.mark.integration


@contextmanager
def preserve_playback(player: SpotifyAdapter) -> Iterator[PlaybackSnapshot]:
    original = player.snapshot()
    try:
        yield original
    finally:
        primary = sys.exc_info()[1]
        errors: list[str] = []
        try:
            current = player.snapshot()
            if not current.connected:
                errors.append("Cannot restore position: player disconnected")
            elif not current.track or not original.track or current.track.key != original.track.key:
                errors.append("Cannot restore original track/position: selection changed; no unsafe queue navigation")
            else:
                # Already-at-target is a no-op, not a successful Seek proof.
                if current.position_ms != original.position_ms:
                    result = player.seek(original.position_ms, expected_identity=current.identity)
                    if not result.ok or not result.observed:
                        errors.append(f"Could not verify original position restore: {result.error or result.reason}")
        except Exception as exc:
            errors.append(f"Position restore raised {type(exc).__name__}")
        # Independent attempt, even if the position read/seek failed. Explicit
        # play/pause avoids a failed snapshot causing an accidental toggle.
        try:
            current = player.snapshot()
            result = None
            if original.status == PlaybackStatus.PLAYING and current.status != PlaybackStatus.PLAYING:
                result = player.play()
            elif original.status == PlaybackStatus.PAUSED and current.status != PlaybackStatus.PAUSED:
                result = player.pause()
            if result is not None and (not result.ok or not result.observed):
                errors.append(f"Could not verify playback status restore: {result.error or result.reason}")
        except Exception as exc:
            errors.append(f"Playback status restore raised {type(exc).__name__}")
        if errors:
            message = "Playback restore problems: " + "; ".join(errors)
            if primary is not None:
                primary.add_note(message)
            else:
                raise AssertionError(message)


@pytest.fixture
def live():
    if os.environ.get("PASSPORT_RUN_INTEGRATION") != "1":
        pytest.skip("Set PASSPORT_RUN_INTEGRATION=1 for actual Windows Spotify")
    if sys.platform != "win32":
        pytest.skip("Actual integration requires Windows")
    adapter = WindowsSpotifyAdapter(startup_timeout=5, confirmation_timeout=3)
    try:
        assert adapter.snapshot().connected, "Open Spotify Desktop and select a normal track"
        yield adapter
    finally:
        adapter.close()


def test_actual_metadata_and_artwork(live):
    from passport_companion.artwork import ArtworkProcessor

    state = live.snapshot()
    assert state.track and state.track.title and state.track.artist and state.track.album
    assert state.track.duration_ms and 0 <= state.position_ms <= state.track.duration_ms
    assert state.status in {PlaybackStatus.PLAYING, PlaybackStatus.PAUSED}
    assert state.artwork, "Choose a track with cover art for this test"
    image = ArtworkProcessor(size=160).process(state.artwork)
    assert image.status == "ok" and image.jpeg


@pytest.mark.controls
def test_actual_transport_and_up_state_machine(live):
    if os.environ.get("PASSPORT_RUN_CONTROLS") != "1":
        pytest.skip("Set PASSPORT_RUN_CONTROLS=1; this changes actual playback")
    with preserve_playback(live) as original:
        assert original.track and original.track.duration_ms and original.track.duration_ms > 15_000
        assert original.capabilities.seek and original.capabilities.next and original.capabilities.previous
        controller = ButtonController(live)
        try:
            if original.status == PlaybackStatus.PLAYING:
                assert live.pause().observed
            away = live.seek(5_000)
            assert away.ok and away.observed, "Must start away from zero to prove Seek(0) moves the timeline"
            assert live.snapshot().position_ms >= 4_500
            first = controller.press("up")
            assert first.ok and first.accepted and first.action == "seek_zero", first
            controller.wait_for_observations(timeout=4)
            assert controller.last_observation and controller.last_observation.observed
            assert live.snapshot().position_ms <= 500
            assert live.snapshot().status == PlaybackStatus.PAUSED
            time.sleep(2.05)
            assert live.seek(6_000).observed
            expired = controller.press("up")
            assert expired.ok and expired.action == "seek_zero", expired
            down = controller.press("down")
            assert down.ok and down.observed and down.action == "next", down
            assert live.snapshot().track.key != original.track.key
            if live.snapshot().status == PlaybackStatus.PLAYING:
                assert live.pause().observed
            assert live.seek(5_000).observed
            assert controller.press("up").accepted
            time.sleep(0.1)
            second = controller.press("up")
            assert second.ok and second.observed and second.action == "previous", second
            assert live.snapshot().track.key == original.track.key, "Next/Previous did not return to original track"
            current = live.snapshot()
            if current.status == PlaybackStatus.PLAYING:
                assert live.pause().observed
            assert controller.press("ok").observed
            assert live.snapshot().status == PlaybackStatus.PLAYING
            assert live.seek(5_000).observed
            assert live.seek(0).observed
            assert live.snapshot().status == PlaybackStatus.PLAYING
            assert live.snapshot().position_ms <= 800
            assert controller.press("ok").observed
            assert live.snapshot().status == PlaybackStatus.PAUSED
        finally:
            controller.close()
