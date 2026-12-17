"""Deterministic time origin for fixtures."""

from __future__ import annotations

import time
from typing import Optional

from .errors import GoldenError
from .models import Timebase

DEFAULT_ALIGNMENT_SECONDS = 600
DEFAULT_LOOKBACK_SECONDS = 7200


def compute_timebase(
    now: Optional[int] = None,
    alignment_seconds: int = DEFAULT_ALIGNMENT_SECONDS,
    lookback_seconds: int = DEFAULT_LOOKBACK_SECONDS,
) -> Timebase:
    """Return an aligned historical base time.

    The base is aligned to ``alignment_seconds`` so bucket boundaries in
    functions such as ``summarize`` are deterministic. All fixture offsets are
    relative to this base, keeping every query away from ``now`` for the whole
    run.
    """

    if alignment_seconds <= 0:
        raise GoldenError("timebase alignment_seconds must be positive")
    if lookback_seconds < 0:
        raise GoldenError("timebase lookback_seconds must not be negative")
    current = int(time.time() if now is None else now)
    base = (current // alignment_seconds) * alignment_seconds - lookback_seconds
    return Timebase(
        base=base,
        alignment_seconds=alignment_seconds,
        lookback_seconds=lookback_seconds,
    )
