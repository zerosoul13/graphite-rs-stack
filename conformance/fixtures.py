"""Discovery and validation of signal fixtures and expected observations."""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import FixtureError

SCHEMA_VERSION = 1
OBSERVATION_ACTIONS = ("render", "config_check", "storage")
VALID_ACTIONS = ("ingest", "wait") + OBSERVATION_ACTIONS
VALID_PROTOCOLS = ("plaintext", "pickle")
NON_FINITE_STRINGS = ("nan", "inf", "-inf", "+inf")
BASE_PLACEHOLDER = re.compile(r"\{base(?:([+-])(\d+))?\}")


@dataclass
class Signal:
    id: str
    title: str
    description: str
    directory: Path
    fixture_path: Path
    expected_path: Path
    profiles: Optional[List[str]]
    requires: List[str]
    tags: List[str]
    steps: List[Dict[str, Any]]
    expected: Dict[str, Any]

    def selected_expected(self, profile: str) -> Dict[str, Any]:
        """Return expected observations, applying any profile override."""

        observations = copy.deepcopy(self.expected["observations"])
        overrides = self.expected.get("profile_overrides", {})
        override = overrides.get(profile)
        if override:
            observations.update(copy.deepcopy(override["observations"]))
        return observations

    def profile_applies(self, profile: str) -> bool:
        return self.profiles is None or profile in self.profiles


def _fail(path: Any, message: str) -> None:
    raise FixtureError(f"{path}: {message}")


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise FixtureError(f"missing file: {path}") from None
    except json.JSONDecodeError as exc:
        raise FixtureError(f"{path}: invalid JSON: {exc}") from None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_ingest_value(value: Any, where: str) -> None:
    if _is_number(value):
        return
    if isinstance(value, str) and value.lower() in NON_FINITE_STRINGS:
        return
    _fail(where, f"ingest value must be a finite number or one of {NON_FINITE_STRINGS!r}")


def validate_expected_value(value: Any, where: str) -> None:
    if value is None or _is_number(value):
        return
    _fail(where, "expected point value must be a finite number or null")


def _validate_series_points(points: Any, where: str) -> None:
    if not isinstance(points, list):
        _fail(where, "points must be a list of [offset, value] pairs")
    previous: Optional[int] = None
    for index, pair in enumerate(points):
        item_where = f"{where}.points[{index}]"
        if not isinstance(pair, list) or len(pair) != 2:
            _fail(item_where, "point must be a two-element [offset, value] list")
        offset, value = pair
        if not _is_int(offset):
            _fail(item_where, "offset must be an integer number of seconds from base")
        if previous is not None and offset <= previous:
            _fail(item_where, "offsets must be strictly increasing")
        previous = offset
        validate_expected_value(value, item_where)


def _validate_render_observation(obs: Any, where: str) -> None:
    if not isinstance(obs, dict):
        _fail(where, "render observation must be an object")
    error_contains = obs.get("error_contains")
    if error_contains is not None:
        if not isinstance(error_contains, list) or not error_contains or not all(
            isinstance(item, str) and item for item in error_contains
        ):
            _fail(where, "error_contains must be a non-empty list of strings")
        if "series" in obs:
            _fail(where, "error_contains cannot be combined with series")
        return
    series = obs.get("series")
    if not isinstance(series, list):
        _fail(where, "render observation requires a 'series' list (use [] to expect no series)")
    names = set()
    for index, item in enumerate(series):
        item_where = f"{where}.series[{index}]"
        if not isinstance(item, dict):
            _fail(item_where, "series entry must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            _fail(item_where, "series name must be a non-empty string")
        if name in names:
            _fail(item_where, f"duplicate series name {name!r}")
        names.add(name)
        if "points" not in item:
            _fail(item_where, "series entry requires points")
        _validate_series_points(item["points"], item_where)
        if "tags" in item:
            if not isinstance(item["tags"], dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in item["tags"].items()
            ):
                _fail(item_where, "series tags must be an object mapping strings to strings")
    order = obs.get("order", "any")
    if order not in ("any", "exact"):
        _fail(where, "order must be 'any' or 'exact'")
    allow_extra = obs.get("allow_extra", False)
    if not isinstance(allow_extra, bool):
        _fail(where, "allow_extra must be a boolean")


def _validate_config_observation(obs: Any, where: str) -> None:
    if not isinstance(obs, dict):
        _fail(where, "config_check observation must be an object")
    if not isinstance(obs.get("accepted"), bool):
        _fail(where, "config_check observation requires boolean 'accepted'")
    message_contains = obs.get("message_contains")
    if message_contains is not None:
        if not isinstance(message_contains, list) or not all(
            isinstance(item, str) and item for item in message_contains
        ):
            _fail(where, "message_contains must be a list of non-empty strings")


def _validate_storage_observation(obs: Any, where: str) -> None:
    if not isinstance(obs, dict):
        _fail(where, "storage observation must be an object")
    rows = obs.get("rows")
    if not isinstance(rows, list):
        _fail(where, "storage observation requires a 'rows' list")
    previous: Optional[int] = None
    for index, row in enumerate(rows):
        item_where = f"{where}.rows[{index}]"
        if not isinstance(row, list) or len(row) != 2:
            _fail(item_where, "row must be a two-element [offset, value] list")
        offset, value = row
        if not _is_int(offset):
            _fail(item_where, "row offset must be an integer number of seconds from base")
        if previous is not None and offset <= previous:
            _fail(item_where, "row offsets must be strictly increasing")
        previous = offset
        validate_expected_value(value, item_where)


def _validate_observation(kind: str, obs: Any, where: str) -> None:
    if kind == "render":
        _validate_render_observation(obs, where)
    elif kind == "config_check":
        _validate_config_observation(obs, where)
    elif kind == "storage":
        _validate_storage_observation(obs, where)
    else:  # pragma: no cover - guarded by caller
        _fail(Path(where), f"unknown observation kind {kind!r}")


def _validate_step(step: Any, signal_dir: Path, where: str, seen_ids: set) -> Optional[str]:
    if not isinstance(step, dict):
        _fail(where, "step must be an object")
    action = step.get("action")
    if action not in VALID_ACTIONS:
        _fail(where, f"action must be one of {VALID_ACTIONS!r}")

    if action == "ingest":
        protocol = step.get("protocol")
        if protocol not in VALID_PROTOCOLS:
            _fail(where, f"protocol must be one of {VALID_PROTOCOLS!r}")
        points = step.get("points", [])
        raw = step.get("raw", [])
        if not isinstance(points, list):
            _fail(where, "points must be a list")
        if not isinstance(raw, list):
            _fail(where, "raw must be a list of strings")
        if protocol == "pickle" and raw:
            _fail(where, "raw payload lines are only supported for plaintext")
        if bool(points) == bool(raw):
            _fail(where, "ingest step requires either points or raw lines, not both")
        for index, point in enumerate(points):
            point_where = f"{where}.points[{index}]"
            if not isinstance(point, dict):
                _fail(point_where, "point must be an object")
            metric = point.get("metric")
            if not isinstance(metric, str) or not metric:
                _fail(point_where, "metric must be a non-empty string")
            if not _is_int(point.get("offset")):
                _fail(point_where, "offset must be an integer number of seconds from base")
            if "value" not in point:
                _fail(point_where, "value is required")
            validate_ingest_value(point["value"], point_where)
        for index, line in enumerate(raw):
            if not isinstance(line, str) or not line:
                _fail(f"{where}.raw[{index}]", "raw line must be a non-empty string")
        protocol_version = step.get("pickle_protocol", 2)
        if not _is_int(protocol_version) or protocol_version < 0:
            _fail(where, "pickle_protocol must be a non-negative integer")
        return None

    if action == "wait":
        seconds = step.get("seconds")
        if not _is_number(seconds) or float(seconds) <= 0:
            _fail(where, "wait seconds must be a positive number")
        return None

    obs_id = step.get("id")
    if not isinstance(obs_id, str) or not obs_id:
        _fail(where, "observation step requires a non-empty 'id'")
    if obs_id in seen_ids:
        _fail(where, f"duplicate observation id {obs_id!r}")
    seen_ids.add(obs_id)

    if action == "render":
        targets = step.get("targets")
        if targets is None and isinstance(step.get("target"), str):
            targets = [step["target"]]
        if not isinstance(targets, list) or not targets or not all(
            isinstance(t, str) and t for t in targets
        ):
            _fail(where, "render step requires a non-empty 'targets' list")
        for bound_name in ("from", "until"):
            bound = step.get(bound_name)
            if not _is_int(bound):
                _fail(where, f"{bound_name} must be an integer number of seconds from base")
            if bound % 60 != 0:
                _fail(where, f"{bound_name} must be a multiple of 60")
        if step["from"] >= step["until"]:
            _fail(where, "render step requires from < until")
        return obs_id

    if action == "config_check":
        file_value = step.get("file")
        if not isinstance(file_value, str) or not file_value:
            _fail(where, "config_check step requires a relative 'file' path")
        resolved = (signal_dir / file_value).resolve()
        try:
            resolved.relative_to(signal_dir.resolve())
        except ValueError:
            _fail(where, "config_check file must stay inside the signal directory")
        if not resolved.is_file():
            _fail(where, f"config_check file does not exist: {file_value}")
        if step.get("expect") not in ("accept", "reject"):
            _fail(where, "config_check expect must be 'accept' or 'reject'")
        return obs_id

    if action == "storage":
        metric = step.get("metric")
        if not isinstance(metric, str) or not metric:
            _fail(where, "storage step requires a non-empty metric")
        for bound_name in ("from", "until"):
            if not _is_int(step.get(bound_name)):
                _fail(where, f"{bound_name} must be an integer number of seconds from base")
        if step["from"] >= step["until"]:
            _fail(where, "storage step requires from < until")
        query = step.get("query", "metric_points")
        if not isinstance(query, str) or not query:
            _fail(where, "storage query must be a non-empty string")
        return obs_id

    return None  # pragma: no cover


def load_signal(signal_dir: Path) -> Signal:
    fixture_path = signal_dir / "fixture.json"
    expected_path = signal_dir / "expected.json"
    fixture = _load_json(fixture_path)
    expected = _load_json(expected_path)

    if not isinstance(fixture, dict):
        _fail(fixture_path, "top level must be an object")
    if fixture.get("schema") != SCHEMA_VERSION:
        _fail(fixture_path, f"schema must be {SCHEMA_VERSION}")
    signal_id = fixture.get("id")
    if signal_id != signal_dir.name:
        _fail(fixture_path, f"id {signal_id!r} must match directory name {signal_dir.name!r}")
    title = fixture.get("title")
    if not isinstance(title, str) or not title:
        _fail(fixture_path, "title must be a non-empty string")
    description = fixture.get("description", "")
    if not isinstance(description, str):
        _fail(fixture_path, "description must be a string")
    profiles = fixture.get("profiles")
    if profiles is not None:
        if not isinstance(profiles, list) or not profiles or not all(
            isinstance(p, str) and p for p in profiles
        ):
            _fail(fixture_path, "profiles must be a non-empty list of strings")
    requires = fixture.get("requires", [])
    if not isinstance(requires, list) or not all(isinstance(r, str) and r for r in requires):
        _fail(fixture_path, "requires must be a list of strings")
    tags = fixture.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) and t for t in tags):
        _fail(fixture_path, "tags must be a list of strings")
    steps = fixture.get("steps")
    if not isinstance(steps, list) or not steps:
        _fail(fixture_path, "steps must be a non-empty list")

    observation_ids: Dict[str, str] = {}
    step_by_observation: Dict[str, Dict[str, Any]] = {}
    seen_observation_ids: set = set()
    for index, step in enumerate(steps):
        step_where = str(fixture_path) + f": steps[{index}]"
        obs_id = _validate_step(step, signal_dir, step_where, seen_observation_ids)
        if obs_id is not None:
            observation_ids[obs_id] = step["action"]
            step_by_observation[obs_id] = step
    if not observation_ids:
        _fail(fixture_path, "signal must define at least one observation step")

    if not isinstance(expected, dict):
        _fail(expected_path, "top level must be an object")
    if expected.get("schema") != SCHEMA_VERSION:
        _fail(expected_path, f"schema must be {SCHEMA_VERSION}")
    if expected.get("signal") != signal_id:
        _fail(expected_path, f"signal {expected.get('signal')!r} must match {signal_id!r}")
    observations = expected.get("observations")
    if not isinstance(observations, dict):
        _fail(expected_path, "observations must be an object keyed by observation id")
    _validate_expected_map(observations, observation_ids, expected_path)
    _validate_expected_semantics(observations, step_by_observation, expected_path)

    overrides = expected.get("profile_overrides", {})
    if not isinstance(overrides, dict):
        _fail(expected_path, "profile_overrides must be an object")
    for profile_name, override in overrides.items():
        if not isinstance(override, dict):
            _fail(expected_path, f"profile_overrides.{profile_name} must be an object")
        override_observations = override.get("observations")
        if not isinstance(override_observations, dict) or not override_observations:
            _fail(expected_path, f"profile_overrides.{profile_name}.observations must be a non-empty object")
        _validate_expected_map(override_observations, observation_ids, expected_path)
        _validate_expected_semantics(override_observations, step_by_observation, expected_path)

    return Signal(
        id=signal_id,
        title=title,
        description=description,
        directory=signal_dir,
        fixture_path=fixture_path,
        expected_path=expected_path,
        profiles=profiles,
        requires=requires,
        tags=tags,
        steps=steps,
        expected=expected,
    )


def _validate_expected_map(
    observations: Dict[str, Any], observation_ids: Dict[str, str], path: Path
) -> None:
    expected_ids = set(observations)
    step_ids = set(observation_ids)
    missing = sorted(step_ids - expected_ids)
    extra = sorted(expected_ids - step_ids)
    if missing:
        _fail(path, f"missing expected observations for: {', '.join(missing)}")
    if extra:
        _fail(path, f"expected observations without a matching step: {', '.join(extra)}")
    for obs_id, spec in observations.items():
        _validate_observation(observation_ids[obs_id], spec, f"{path}: observations.{obs_id}")


def _validate_expected_semantics(
    observations: Dict[str, Any],
    step_by_observation: Dict[str, Dict[str, Any]],
    path: Path,
) -> None:
    for obs_id, spec in observations.items():
        step = step_by_observation[obs_id]
        action = step["action"]
        if action == "config_check":
            should_accept = step["expect"] == "accept"
            if spec["accepted"] is not should_accept:
                _fail(
                    path,
                    f"observations.{obs_id}.accepted must match step expect {step['expect']!r}",
                )
        elif action == "render" and "series" in spec:
            lower = step["from"]
            upper = step["until"]
            for series in spec["series"]:
                for offset, _ in series["points"]:
                    if not (lower < offset <= upper):
                        _fail(
                            path,
                            f"observations.{obs_id} point offset {offset} must be in ({lower}, {upper}]",
                        )


def discover_signals(signals_dir: Path) -> List[Signal]:
    if not signals_dir.is_dir():
        raise FixtureError(f"signals directory does not exist: {signals_dir}")
    signals: List[Signal] = []
    for child in sorted(signals_dir.iterdir(), key=lambda item: item.name):
        if not child.is_dir() or child.name.startswith(".") or child.name.startswith("_"):
            continue
        signals.append(load_signal(child))
    if not signals:
        raise FixtureError(f"no signal directories found under {signals_dir}")
    return signals


def substitute_base(text: str, base: int) -> str:
    """Replace ``{base}`` and ``{base+N}``/``{base-N}`` placeholders."""

    def replace(match: re.Match) -> str:
        sign, amount = match.groups()
        value = base
        if sign == "+":
            value += int(amount)
        elif sign == "-":
            value -= int(amount)
        return str(value)

    return BASE_PLACEHOLDER.sub(replace, text)
