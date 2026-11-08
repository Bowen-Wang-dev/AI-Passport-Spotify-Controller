"""Host-side values; no device, network server or audio data structures."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


class PlaybackStatus(str, Enum):
    PLAYING = "playing"
    PAUSED = "paused"
    STOPPED = "stopped"
    CHANGING = "changing_track"
    DISCONNECTED = "disconnected"
    AD = "ad"


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    album: str
    duration_ms: int | None

    @property
    def key(self) -> tuple[str, str, str, int | None]:
        return self.title, self.artist, self.album, self.duration_ms


@dataclass(frozen=True)
class Capabilities:
    seek: bool = False
    next: bool = False
    previous: bool = False
    play: bool = False
    pause: bool = False


@dataclass(frozen=True)
class PlaybackSnapshot:
    track: Track | None = None
    status: PlaybackStatus = PlaybackStatus.DISCONNECTED
    position_ms: int = 0
    capabilities: Capabilities = field(default_factory=Capabilities)
    artwork: bytes = field(default=b"", repr=False)
    connection_id: int = 0
    track_revision: int = 0
    error: str | None = None
    timeline_position_ms: int | None = None
    generation: int = 0
    # Local monotonic times. libspotifyctl 0.3.4 does not expose SMTC
    # TimelineProperties.LastUpdatedTime, so the true update time is unknown.
    timeline_received_at: float | None = None
    timeline_source: str = "none"
    observed_at: float | None = None

    @property
    def connected(self) -> bool:
        return self.status != PlaybackStatus.DISCONNECTED

    @property
    def identity(self) -> tuple[object, ...] | None:
        if not self.connected or self.track is None:
            return None
        return self.connection_id, self.track_revision, self.track.key


@dataclass(frozen=True)
class ControlResult:
    """Layered outcome. ``accepted``: the player took the request. ``observed``:
    fresh player state later proved the effect. ``pending``: evidence is still
    being gathered asynchronously. ``reason`` explains a missing observation
    even when ``ok`` is true (an accepted Seek is a valid UP operation)."""

    action: str
    ok: bool
    error: str | None = None
    detail: str = ""
    accepted: bool = False
    observed: bool = False
    pending: bool = False
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.ok or self.observed or self.pending:
            object.__setattr__(self, "accepted", True)

    @property
    def confirmed(self) -> bool:
        return self.observed

    @property
    def state(self) -> str:
        if not self.accepted:
            return "rejected"
        if self.observed:
            return "observed"
        return "pending" if self.pending else "accepted_unconfirmed"


@dataclass(frozen=True)
class SeekRequest:
    """Seek dispatch receipt; ``dispatched_at`` is monotonic invocation time.

    Acceptance succeeds immediately with ``pending=True``. Observation is separate
    and may finish successfully without fresh evidence (``reason`` explains why).
    """

    result: ControlResult
    position_ms: int
    before: PlaybackSnapshot | None = None
    dispatched_at: float = 0.0


class SpotifyAdapter(Protocol):
    def snapshot(self) -> PlaybackSnapshot: ...
    def play(self) -> ControlResult: ...
    def pause(self) -> ControlResult: ...
    def next(self) -> ControlResult: ...
    def previous(self, *, expected_identity: tuple[object, ...] | None = None,
                 valid_until: float | None = None) -> ControlResult: ...
    def request_seek(self, position_ms: int, *,
                     expected_identity: tuple[object, ...] | None = None) -> SeekRequest: ...
    def observe_seek(self, request: SeekRequest, *,
                     cancelled: Callable[[], bool] = lambda: False) -> ControlResult: ...
    def seek(self, position_ms: int, *,
             expected_identity: tuple[object, ...] | None = None) -> ControlResult: ...
    def close(self) -> None: ...
