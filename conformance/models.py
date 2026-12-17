"""Shared data structures for fixtures, observations, and reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class Timebase:
    """The per-run time origin that fixture offsets are relative to."""

    base: int
    alignment_seconds: int
    lookback_seconds: int


@dataclass(frozen=True)
class Point:
    timestamp: int
    value: Optional[float]


@dataclass
class Series:
    name: str
    points: List[Point] = field(default_factory=list)
    tags: Dict[str, str] = field(default_factory=dict)


@dataclass
class Diff:
    observation: str
    kind: str
    message: str
    path: Optional[str] = None
    expected: Any = None
    actual: Any = None

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "observation": self.observation,
            "kind": self.kind,
            "message": self.message,
        }
        if self.path is not None:
            result["path"] = self.path
        result["expected"] = self.expected
        result["actual"] = self.actual
        return result


@dataclass
class ObservationResult:
    id: str
    kind: str
    status: str
    duration_ms: int
    diffs: List[Diff] = field(default_factory=list)
    expected: Optional[Dict[str, Any]] = None
    actual: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "diffs": [d.to_dict() for d in self.diffs],
        }
        if self.expected is not None:
            result["expected"] = self.expected
        if self.actual is not None:
            result["actual"] = self.actual
        if self.error is not None:
            result["error"] = self.error
        return result


@dataclass
class SignalResult:
    id: str
    title: str
    status: str
    duration_ms: int
    profiles: Optional[List[str]] = None
    tags: List[str] = field(default_factory=list)
    observations: List[ObservationResult] = field(default_factory=list)
    reason: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "observations": [o.to_dict() for o in self.observations],
        }
        if self.profiles is not None:
            result["profiles"] = list(self.profiles)
        if self.tags:
            result["tags"] = list(self.tags)
        if self.reason is not None:
            result["reason"] = self.reason
        if self.error is not None:
            result["error"] = self.error
        return result
