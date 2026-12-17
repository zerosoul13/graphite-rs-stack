"""Carbon plaintext and pickle payload encoding and TCP delivery."""

from __future__ import annotations

import pickle
import socket
import struct
from typing import Any, Dict, List, Tuple

from .errors import ObservationError
from .fixtures import substitute_base

NON_FINITE_WIRE_VALUES = {
    "nan": "NaN",
    "inf": "Inf",
    "-inf": "-Inf",
    "+inf": "+Inf",
}


def _format_plaintext_value(value: Any) -> str:
    if isinstance(value, str):
        return NON_FINITE_WIRE_VALUES[value.lower()]
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return repr(float(value))


def _format_pickle_value(value: Any) -> Any:
    if isinstance(value, str):
        return float(value)
    return value


def encode_plaintext(step: Dict[str, Any], base: int) -> bytes:
    lines: List[str] = []
    for point in step.get("points", []):
        timestamp = base + int(point["offset"])
        lines.append(
            "{} {} {}".format(
                point["metric"],
                _format_plaintext_value(point["value"]),
                timestamp,
            )
        )
    for raw_line in step.get("raw", []):
        rendered = substitute_base(raw_line, base)
        if not rendered.endswith("\n"):
            rendered += "\n"
        lines.append(rendered)
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines).encode("utf-8")


def encode_pickle(step: Dict[str, Any], base: int) -> bytes:
    points: List[Tuple[str, Tuple[int, Any]]] = []
    for point in step.get("points", []):
        timestamp = base + int(point["offset"])
        points.append((point["metric"], (timestamp, _format_pickle_value(point["value"]))))
    payload = pickle.dumps(points, protocol=int(step.get("pickle_protocol", 2)))
    return struct.pack("!L", len(payload)) + payload


def encode_ingest(step: Dict[str, Any], base: int) -> bytes:
    protocol = step["protocol"]
    if protocol == "plaintext":
        return encode_plaintext(step, base)
    if protocol == "pickle":
        return encode_pickle(step, base)
    raise ObservationError(f"unsupported carbon ingest protocol: {protocol}")


def send_tcp(endpoint: Dict[str, Any], payload: bytes, timeout: float = 10.0) -> None:
    host = endpoint["host"]
    port = endpoint["port"]
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(payload)
            connection.shutdown(socket.SHUT_WR)
    except OSError as exc:
        raise ObservationError(
            f"failed to send ingest payload to {host}:{port}: {exc}"
        ) from exc
