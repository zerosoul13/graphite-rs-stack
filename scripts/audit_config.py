#!/usr/bin/env python3
"""Audit existing Graphite component configs against the Rust ports.

Reads a carbon-relay-ng / carbon-relay-rs TOML config, a go-carbon /
go-carbon-rs TOML config, or a legacy graphite-api YAML/Python config and
reports every option as one of:

  accepted  parsed and effective in the Rust component
  mapped    accepted and provided by a different Rust/ClickHouse mechanism
  inert     accepted by the parser but has no runtime effect (known difference)
  rejected  unsupported or unknown; carries a named error and fails the audit

The output is deterministic and machine-readable with --json. Exit status is 0
when no option is rejected, 1 when any option is rejected, and 2 for usage or
file errors. This script is intentionally dependency-free (Python 3.9+).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SCHEMA = 1
STATUSES = ("accepted", "mapped", "inert", "rejected")

# ---------------------------------------------------------------------------
# Minimal TOML subset parser (tables, array tables, dotted keys, strings,
# booleans, numbers, arrays, inline tables). Fails loudly on unsupported syntax.
# ---------------------------------------------------------------------------


class ConfigSyntaxError(ValueError):
    pass


class _TomlParser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.length = len(text)
        self.root: Dict[str, Any] = {}
        self.current = self.root

    def line(self) -> int:
        return self.text.count("\n", 0, self.pos) + 1

    def error(self, message: str) -> ConfigSyntaxError:
        return ConfigSyntaxError("line {}: {}".format(self.line(), message))

    def peek(self) -> str:
        return self.text[self.pos] if self.pos < self.length else ""

    def skip_inline(self) -> None:
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch in " \t\r":
                self.pos += 1
            elif ch == "#":
                while self.pos < self.length and self.text[self.pos] != "\n":
                    self.pos += 1
            else:
                return

    def skip_space_and_newlines(self) -> None:
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch in " \t\r\n":
                self.pos += 1
            elif ch == "#":
                while self.pos < self.length and self.text[self.pos] != "\n":
                    self.pos += 1
            else:
                return

    def parse(self) -> Dict[str, Any]:
        while True:
            self.skip_space_and_newlines()
            if self.pos >= self.length:
                return self.root
            if self.peek() == "[":
                self.parse_header()
            else:
                key_path = self.parse_key_path()
                self.skip_inline()
                if self.peek() != "=":
                    raise self.error("expected '=' after key")
                self.pos += 1
                self.skip_inline()
                value = self.parse_value()
                self.set_value(self.current, key_path, value)
                self.skip_inline()
                if self.pos < self.length and self.text[self.pos] == "\n":
                    self.pos += 1
                elif self.pos < self.length:
                    raise self.error("unexpected trailing content")

    def parse_header(self) -> None:
        assert self.text[self.pos] == "["
        is_array = self.text.startswith("[[", self.pos)
        self.pos += 2 if is_array else 1
        self.skip_inline()
        path = self.parse_key_path(stop_on_bracket=True)
        self.skip_inline()
        if is_array:
            if not self.text.startswith("]]", self.pos):
                raise self.error("expected ']]'")
            self.pos += 2
        else:
            if self.peek() != "]":
                raise self.error("expected ']'")
            self.pos += 1
        self.skip_inline()
        if self.pos < self.length and self.text[self.pos] == "\n":
            self.pos += 1
        elif self.pos < self.length:
            raise self.error("unexpected content after table header")
        target = self.root
        for index, part in enumerate(path):
            last = index == len(path) - 1
            if last and is_array:
                existing = target.setdefault(part, [])
                if not isinstance(existing, list):
                    raise self.error("{} is not an array of tables".format(part))
                table: Dict[str, Any] = {}
                existing.append(table)
                self.current = table
            else:
                existing = target.get(part)
                if existing is None:
                    existing = {}
                    target[part] = existing
                if last and is_array:
                    raise self.error("array table must be the last path component")
                if isinstance(existing, list):
                    if not existing or not isinstance(existing[-1], dict):
                        raise self.error("{} is not a table".format(part))
                    existing = existing[-1]
                if not isinstance(existing, dict):
                    raise self.error("{} is not a table".format(part))
                target = existing
                if last:
                    self.current = target

    def parse_key_path(self, stop_on_bracket: bool = False) -> List[str]:
        parts: List[str] = []
        while True:
            self.skip_inline()
            ch = self.peek()
            if ch in ('"', "'"):
                parts.append(self.parse_string())
            else:
                start = self.pos
                while self.pos < self.length and re.match(
                    r"[A-Za-z0-9_-]", self.text[self.pos]
                ):
                    self.pos += 1
                if start == self.pos:
                    raise self.error("expected key")
                parts.append(self.text[start : self.pos])
            self.skip_inline()
            if self.peek() == ".":
                self.pos += 1
                continue
            return parts

    def parse_string(self) -> str:
        quote = self.text[self.pos]
        triple = self.text.startswith(quote * 3, self.pos)
        if triple:
            self.pos += 3
            end = self.text.find(quote * 3, self.pos)
            if end < 0:
                raise self.error("unterminated multiline string")
            raw = self.text[self.pos : end]
            self.pos = end + 3
            if raw.startswith("\n"):
                raw = raw[1:]
            if quote == '"':
                return self._unescape(raw)
            return raw
        self.pos += 1
        chars: List[str] = []
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch == quote:
                self.pos += 1
                return "".join(chars) if quote == '"' else self._unescape_literal("".join(chars))
            if ch == "\n":
                raise self.error("unterminated string")
            if quote == '"' and ch == "\\":
                chars.append(ch)
                self.pos += 1
                if self.pos < self.length:
                    chars.append(self.text[self.pos])
                    self.pos += 1
                continue
            chars.append(ch)
            self.pos += 1
        raise self.error("unterminated string")

    def _unescape_literal(self, raw: str) -> str:
        return raw

    def _unescape(self, raw: str) -> str:
        # TOML basic strings use JSON-like escapes; reuse a small decoder.
        out: List[str] = []
        i = 0
        while i < len(raw):
            ch = raw[i]
            if ch != "\\":
                out.append(ch)
                i += 1
                continue
            i += 1
            if i >= len(raw):
                raise self.error("trailing backslash in string")
            esc = raw[i]
            i += 1
            mapped = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "b": "\b", "f": "\f"}
            if esc in mapped:
                out.append(mapped[esc])
            elif esc == "u" and i + 4 <= len(raw):
                out.append(chr(int(raw[i : i + 4], 16)))
                i += 4
            elif esc == "U" and i + 8 <= len(raw):
                out.append(chr(int(raw[i : i + 8], 16)))
                i += 8
            else:
                raise self.error("unsupported string escape \\{}".format(esc))
        return "".join(out)

    def parse_value(self) -> Any:
        self.skip_inline()
        ch = self.peek()
        if ch in ('"', "'"):
            return self.parse_string()
        if ch == "[":
            return self.parse_array()
        if ch == "{":
            return self.parse_inline_table()
        start = self.pos
        while self.pos < self.length and self.text[self.pos] not in ",]}#\n":
            self.pos += 1
        token = self.text[start : self.pos].strip()
        if not token:
            raise self.error("expected value")
        if token == "true":
            return True
        if token == "false":
            return False
        cleaned = token.replace("_", "")
        if re.match(r"^[+-]?[0-9]+$", cleaned):
            try:
                return int(cleaned)
            except ValueError:
                pass
        if re.match(r"^[+-]?(?:[0-9]*\.[0-9]+|[0-9]+[eE][+-]?[0-9]+|[0-9]*\.[0-9]+[eE][+-]?[0-9]+)$", cleaned):
            try:
                return float(cleaned)
            except ValueError:
                pass
        raise self.error("unsupported TOML value {!r}".format(token))

    def parse_array(self) -> List[Any]:
        self.pos += 1
        items: List[Any] = []
        while True:
            self.skip_space_and_newlines()
            if self.peek() == "]":
                self.pos += 1
                return items
            items.append(self.parse_value())
            self.skip_space_and_newlines()
            if self.peek() == ",":
                self.pos += 1
                continue
            if self.peek() == "]":
                self.pos += 1
                return items
            raise self.error("expected ',' or ']' in array")

    def parse_inline_table(self) -> Dict[str, Any]:
        self.pos += 1
        table: Dict[str, Any] = {}
        while True:
            self.skip_inline()
            if self.peek() == "}":
                self.pos += 1
                return table
            path = self.parse_key_path()
            self.skip_inline()
            if self.peek() != "=":
                raise self.error("expected '=' in inline table")
            self.pos += 1
            self.skip_inline()
            self.set_value(table, path, self.parse_value())
            self.skip_inline()
            if self.peek() == ",":
                self.pos += 1
                continue
            if self.peek() == "}":
                self.pos += 1
                return table
            raise self.error("expected ',' or '}' in inline table")

    def set_value(self, table: Dict[str, Any], path: List[str], value: Any) -> None:
        target = table
        for part in path[:-1]:
            next_table = target.get(part)
            if next_table is None:
                next_table = {}
                target[part] = next_table
            if not isinstance(next_table, dict):
                raise self.error("{} is not a table".format(part))
            target = next_table
        leaf = path[-1]
        if leaf in target:
            raise self.error("duplicate key {!r}".format(leaf))
        target[leaf] = value


def parse_toml(text: str) -> Dict[str, Any]:
    return _TomlParser(text).parse()


# ---------------------------------------------------------------------------
# Minimal YAML subset parser for legacy graphite-api configuration files.
# ---------------------------------------------------------------------------


class _YamlParser:
    def __init__(self, text: str) -> None:
        self.lines: List[Tuple[int, int, str]] = []
        for number, raw in enumerate(text.splitlines(), start=1):
            if "\t" in raw[: len(raw) - len(raw.lstrip())]:
                raise ConfigSyntaxError("line {}: tabs are not allowed in YAML indentation".format(number))
            stripped = self._strip_comment(raw).rstrip()
            if not stripped or stripped.strip() in ("---", "..."):
                continue
            indent = len(stripped) - len(stripped.lstrip(" "))
            self.lines.append((number, indent, stripped.strip()))
        self.index = 0

    @staticmethod
    def _strip_comment(line: str) -> str:
        in_single = False
        in_double = False
        escaped = False
        for i, ch in enumerate(line):
            if escaped:
                escaped = False
                continue
            if ch == "\\" and in_double:
                escaped = True
                continue
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == "#" and not in_single and not in_double:
                if i == 0 or line[i - 1].isspace():
                    return line[:i]
        return line

    def parse(self) -> Any:
        if not self.lines:
            return {}
        value = self.parse_block(self.lines[0][1])
        if self.index != len(self.lines):
            number, _, _ = self.lines[self.index]
            raise ConfigSyntaxError("line {}: unexpected content".format(number))
        return value

    def parse_block(self, indent: int) -> Any:
        if self.index >= len(self.lines):
            return None
        number, current_indent, content = self.lines[self.index]
        if current_indent < indent:
            return None
        if content.startswith("- ") or content == "-":
            return self.parse_list(indent)
        return self.parse_mapping(indent)

    def parse_list(self, indent: int) -> List[Any]:
        items: List[Any] = []
        while self.index < len(self.lines):
            number, current_indent, content = self.lines[self.index]
            if current_indent < indent:
                break
            if current_indent > indent:
                raise ConfigSyntaxError("line {}: unexpected indentation in list".format(number))
            if not (content.startswith("- ") or content == "-"):
                break
            self.index += 1
            rest = content[2:].strip() if content.startswith("- ") else ""
            if not rest:
                if self.index < len(self.lines) and self.lines[self.index][1] > indent:
                    items.append(self.parse_block(self.lines[self.index][1]))
                else:
                    items.append(None)
            elif ":" in rest and not rest.startswith(("'", '"', "[", "{")) and self._has_mapping_colon(rest):
                # Inline mapping start in a list item: support simple form only.
                key, value = self.split_mapping(rest, number)
                entry: Dict[str, Any] = {}
                entry[key] = self.parse_scalar(value, number)
                if self.index < len(self.lines) and self.lines[self.index][1] > indent:
                    nested = self.parse_block(self.lines[self.index][1])
                    if isinstance(nested, dict):
                        entry.update(nested)
                items.append(entry)
            else:
                items.append(self.parse_scalar(rest, number))
        return items

    def parse_mapping(self, indent: int) -> Dict[str, Any]:
        mapping: Dict[str, Any] = {}
        while self.index < len(self.lines):
            number, current_indent, content = self.lines[self.index]
            if current_indent < indent:
                break
            if current_indent > indent:
                raise ConfigSyntaxError("line {}: unexpected indentation".format(number))
            if content.startswith("- "):
                break
            key, raw_value = self.split_mapping(content, number)
            self.index += 1
            if raw_value.strip() == "":
                if self.index < len(self.lines) and self.lines[self.index][1] > indent:
                    mapping[key] = self.parse_block(self.lines[self.index][1])
                else:
                    mapping[key] = None
            else:
                mapping[key] = self.parse_scalar(raw_value.strip(), number)
        return mapping

    @staticmethod
    def _has_mapping_colon(content: str) -> bool:
        in_single = False
        in_double = False
        for i, ch in enumerate(content):
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == ":" and not in_single and not in_double:
                if i + 1 == len(content) or content[i + 1].isspace():
                    return True
        return False

    @classmethod
    def split_mapping(cls, content: str, number: int) -> Tuple[str, str]:
        in_single = False
        in_double = False
        for i, ch in enumerate(content):
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == ":" and not in_single and not in_double:
                if i + 1 == len(content) or content[i + 1].isspace():
                    key = content[:i].strip()
                    if not key:
                        raise ConfigSyntaxError("line {}: empty key".format(number))
                    return key.strip("'\""), content[i + 1 :]
        raise ConfigSyntaxError("line {}: expected 'key: value'".format(number))

    def parse_scalar(self, raw: str, number: int) -> Any:
        text = raw.strip()
        if not text:
            return None
        if text.startswith('"') and text.endswith('"') and len(text) >= 2:
            try:
                return json.loads(text)
            except ValueError:
                return text[1:-1]
        if text.startswith("'") and text.endswith("'") and len(text) >= 2:
            return text[1:-1].replace("''", "'")
        if text.startswith("[") and text.endswith("]"):
            inner = text[1:-1].strip()
            if not inner:
                return []
            return [self.parse_scalar(part.strip(), number) for part in inner.split(",")]
        if text.startswith("{") and text.endswith("}"):
            inner = text[1:-1].strip()
            result: Dict[str, Any] = {}
            if inner:
                for part in inner.split(","):
                    if ":" not in part:
                        raise ConfigSyntaxError("line {}: invalid inline mapping".format(number))
                    key, value = part.split(":", 1)
                    result[key.strip().strip("'\"")] = self.parse_scalar(value, number)
            return result
        lowered = text.lower()
        if lowered in ("true", "yes", "on"):
            return True
        if lowered in ("false", "no", "off"):
            return False
        if lowered in ("null", "~"):
            return None
        if re.match(r"^[+-]?[0-9]+$", text):
            return int(text)
        if re.match(r"^[+-]?[0-9]*\.[0-9]+$", text):
            return float(text)
        return text


def parse_yaml(text: str) -> Any:
    return _YamlParser(text).parse()


# ---------------------------------------------------------------------------
# Finding model and helpers
# ---------------------------------------------------------------------------


def finding(
    option: str,
    status: str,
    detail: str = "",
    error: Optional[str] = None,
    value: Any = None,
) -> Dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(status)
    item: Dict[str, Any] = {"option": option, "status": status}
    if value is not None:
        leaf = option.lower().rsplit(".", 1)[-1]
        if any(word in leaf for word in ("password", "apikey", "api_key", "secret", "token")):
            item["value"] = "<redacted>" if str(value) else "<empty>"
        else:
            item["value"] = value
    if detail:
        item["detail"] = detail
    if error:
        item["error"] = error
    return item


def summarize(findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    summary = {status: 0 for status in STATUSES}
    for item in findings:
        summary[item["status"]] += 1
    summary["ok"] = summary["rejected"] == 0
    return summary


def describe_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True)
    return str(value)


DURATION_RE = re.compile(
    r"^(?:[0-9]+(?:\.[0-9]+)?(?:ns|us|µs|ms|s|m|h))+$"
)


def valid_duration(value: Any) -> bool:
    if value == 0:
        return True
    if not isinstance(value, str):
        return False
    text = value.strip()
    if text in ("0", "0s"):
        return True
    if text.startswith(("+", "-")):
        return False
    return bool(DURATION_RE.match(text))


def duration_seconds(value: Any) -> Optional[float]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text in ("0", "0s"):
        return 0.0
    if not DURATION_RE.match(text):
        return None
    units = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}
    total = 0.0
    for number, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)(ns|us|µs|ms|s|m|h)", text):
        total += float(number) * units[unit]
    return total


def lower_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k).lower(): lower_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [lower_keys(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# carbon-relay-rs (upstream carbon-relay-ng TOML shape) audit
# ---------------------------------------------------------------------------

RELAY_TOP_ACCEPTED = {
    "instance",
    "listen_addr",
    "pickle_addr",
    "spool_dir",
    "plain_read_timeout",
    "pickle_read_timeout",
    "validation_level_legacy",
    "validation_level_m20",
    "validate_order",
    "prometheus_addr",
    "route",
    "init",
    "instrumentation",
    "amqp",
    "blocklist",
    "blacklist",
    "aggregation",
    "rewriter",
}
RELAY_TOP_INERT = {
    "admin_addr": "ignored with a warning: the admin and HTTP interfaces are not provided (ADR 0001)",
    "http_addr": "ignored with a warning: the admin and HTTP interfaces are not provided (ADR 0001)",
    "log_level": "accepted by the relay parser but has no effect (open gap relay.config.inert-fields)",
    "pid_file": "accepted by the relay parser but no PID file is written (open gap relay.config.inert-fields)",
    "max_procs": "accepted by the relay parser but does not limit threads or CPUs (open gap relay.config.inert-fields)",
    "bad_metrics_max_age": "accepted by the relay parser but bad metrics are not stored (open gap: bad-metric retention)",
    "first_only": "accepted legacy upstream setting; unused by the Rust relay",
}
RELAY_ROUTE_TYPES = {
    "sendAllMatch",
    "sendFirstMatch",
    "consistentHashing",
    "consistentHashing-v2",
    "grafanaNet",
}
RELAY_ROUTE_KEYS = {
    "key",
    "type",
    "prefix",
    "notprefix",
    "substr",
    "sub",
    "notsub",
    "regex",
    "notregex",
    "destinations",
    "addr",
    "apikey",
    "schemasfile",
    "aggregationfile",
    "orgid",
    "bufsize",
    "flushmaxnum",
    "flushmaxwait",
    "timeout",
    "concurrency",
    "sslverify",
    "blocking",
    "spool",
    "errbackoffmin",
    "errbackofffactor",
}
RELAY_GRAFANA_KEYS = {
    "addr",
    "apikey",
    "schemasfile",
    "aggregationfile",
    "orgid",
    "bufsize",
    "flushmaxnum",
    "flushmaxwait",
    "timeout",
    "concurrency",
    "sslverify",
    "blocking",
    "errbackoffmin",
    "errbackofffactor",
}
RELAY_MATCHER_KEYS = {"prefix", "notprefix", "substr", "sub", "notsub", "regex", "notregex"}
RELAY_AMQP_KEYS = {
    "amqp_enabled",
    "amqp_host",
    "amqp_port",
    "amqp_vhost",
    "amqp_user",
    "amqp_password",
    "amqp_exchange",
    "amqp_queue",
    "amqp_key",
    "amqp_durable",
    "amqp_exclusive",
    "amqp_heartbeat",
    "amqp_retry",
    "amqp_retrydelay",
}
RELAY_DEST_ACCEPTED = {
    "prefix",
    "notPrefix",
    "sub",
    "notSub",
    "regex",
    "notRegex",
    "flush",
    "reconn",
    "connbuf",
    "iobuf",
    "pickle",
    "spool",
    "spoolbuf",
    "spoolmaxbytesperfile",
    "spoolsyncevery",
    "spoolsyncperiod",
    "unspoolsleep",
}
RELAY_DEST_MATCHERS = {"prefix", "notPrefix", "sub", "notSub", "regex", "notRegex"}


def audit_relay_destination(text: str, option_prefix: str) -> Tuple[List[Dict[str, Any]], bool]:
    findings: List[Dict[str, Any]] = []
    words = text.split()
    if not words:
        findings.append(
            finding(
                option_prefix,
                "rejected",
                "addr not set for endpoint",
                error="relay.invalid-destination",
            )
        )
        return findings, False
    address = words[0]
    parts = address.split(":")
    instance = ""
    if len(parts) == 3:
        address = ":".join(parts[:2])
        instance = parts[2]
    findings.append(
        finding(
            option_prefix,
            "accepted",
            "destination {}:{}".format(address, instance) if instance else "destination {}".format(address),
            value=words[0],
        )
    )
    has_matcher = False
    ok = True
    for word in words[1:]:
        if "=" not in word:
            findings.append(
                finding(
                    "{}.{}".format(option_prefix, word),
                    "rejected",
                    'unrecognized destination option "{}"'.format(word),
                    error="relay.invalid-destination",
                )
            )
            ok = False
            continue
        name, value = word.split("=", 1)
        path = "{}.{}".format(option_prefix, name)
        if name == "spoolsleep":
            try:
                number = int(value)
                allowed = number >= 0
            except ValueError:
                allowed = False
            if allowed:
                findings.append(
                    finding(
                        path,
                        "inert",
                        "accepted and ignored: replay goes straight to disk (ADR 0005)",
                        value=value,
                    )
                )
            else:
                findings.append(
                    finding(
                        path,
                        "rejected",
                        "spoolsleep needs a non-negative number, got {!r}".format(value),
                        error="relay.invalid-destination",
                    )
                )
                ok = False
            continue
        if name not in RELAY_DEST_ACCEPTED:
            findings.append(
                finding(
                    path,
                    "rejected",
                    'unsupported destination option "{}"'.format(word),
                    error="relay.unsupported.destination-option",
                )
            )
            ok = False
            continue
        if name in RELAY_DEST_MATCHERS:
            has_matcher = True
            findings.append(finding(path, "accepted", "destination matcher", value=value))
            continue
        if name == "pickle":
            if value not in ("true", "false"):
                findings.append(
                    finding(
                        path,
                        "rejected",
                        'pickle needs "true" or "false", got {!r}'.format(value),
                        error="relay.invalid-destination",
                    )
                )
                ok = False
            else:
                findings.append(finding(path, "accepted", "pickle wire format", value=value))
            continue
        if name == "spool":
            if value not in ("true", "false"):
                findings.append(
                    finding(
                        path,
                        "rejected",
                        'spool needs "true" or "false", got {!r}'.format(value),
                        error="relay.invalid-destination",
                    )
                )
                ok = False
            else:
                note = "disk spool during outages" if value == "true" else "spool disabled"
                findings.append(finding(path, "accepted", note, value=value))
            continue
        try:
            number = int(value)
        except ValueError:
            number = -1
        if name in ("connbuf", "unspoolsleep"):
            allowed = number >= 0
        else:
            allowed = number > 0
        if not allowed:
            findings.append(
                finding(
                    path,
                    "rejected",
                    "{} needs {}, got {!r}".format(
                        name,
                        "a non-negative number" if name in ("connbuf", "unspoolsleep") else "a positive number",
                        value,
                    ),
                    error="relay.invalid-destination",
                )
            )
            ok = False
        else:
            findings.append(finding(path, "accepted", "destination option", value=value))
    return findings, ok and has_matcher


def validate_init_command(
    command: str, route_index: int
) -> Tuple[List[Dict[str, Any]], bool, Optional[Dict[str, Any]]]:
    """Validate an [init] command, mirroring crates/relay/src/imperatives.rs."""
    findings: List[Dict[str, Any]] = []
    prefix = "init.cmds[{}]".format(route_index)
    error_name = "relay.unsupported.init-command"
    marked = command.replace("  ", " ## ")
    groups = [group.split() for group in marked.split("##")]
    head = groups[0] if groups else []
    if len(head) < 3 or head[0] != "addRoute" or head[1] not in RELAY_ROUTE_TYPES:
        findings.append(
            finding(
                prefix,
                "rejected",
                "unsupported init command: {}".format(command),
                error=error_name,
            )
        )
        return findings, False, None
    kind, key, options = head[1], head[2], head[3:]
    findings.append(finding(prefix, "accepted", "addRoute {} {}".format(kind, key), value=command))
    if kind == "grafanaNet":
        settings = [group for group in groups if group]
        if len(settings) < 2:
            findings.append(
                finding(prefix, "rejected", "unsupported init command: {}".format(command), error=error_name)
            )
            return findings, False, None
        parts = settings[1]
        if len(parts) < 3:
            findings.append(
                finding(prefix, "rejected", "unsupported init command: {}".format(command), error=error_name)
            )
            return findings, False, None
        allowed = {
            "aggregationFile",
            "blocking",
            "spool",
            "sslverify",
            "concurrency",
            "bufSize",
            "flushMaxNum",
            "flushMaxWait",
            "timeout",
            "orgId",
            "errBackoffMin",
            "errBackoffFactor",
        }
        for option in parts[3:]:
            if "=" not in option:
                findings.append(
                    finding(
                        "{}.{}".format(prefix, option),
                        "rejected",
                        "unsupported init command: {}".format(command),
                        error=error_name,
                    )
                )
                return findings, False, None
            name, value = option.split("=", 1)
            if name not in allowed:
                findings.append(
                    finding(
                        "{}.{}".format(prefix, name),
                        "rejected",
                        "unsupported init command: {}".format(command),
                        error=error_name,
                    )
                )
                return findings, False, None
            status = "inert" if name == "spool" else "accepted"
            detail = "accepted and ignored for grafanaNet" if name == "spool" else "grafanaNet option"
            findings.append(finding("{}.{}".format(prefix, name), status, detail, value=value))
        return findings, True, {"type": kind, "key": key}
    for option in options:
        if "=" not in option:
            findings.append(
                finding(prefix, "rejected", "unsupported init command: {}".format(command), error=error_name)
            )
            return findings, False, None
        name, value = option.split("=", 1)
        if name not in RELAY_MATCHER_KEYS:
            findings.append(
                finding(
                    "{}.{}".format(prefix, name),
                    "rejected",
                    "unsupported init command: {}".format(command),
                    error=error_name,
                )
            )
            return findings, False, None
        findings.append(finding("{}.{}".format(prefix, name), "accepted", "route matcher", value=value))
    destinations = [group for group in groups[1:] if group]
    parsed_ok = True
    dest_has_matcher = []
    for dest_index, words in enumerate(destinations):
        dest_text = " ".join(words)
        dest_findings, has_matcher = audit_relay_destination(
            dest_text, "{}.destinations[{}]".format(prefix, dest_index)
        )
        findings.extend(dest_findings)
        if any(item["status"] == "rejected" for item in dest_findings):
            parsed_ok = False
        dest_has_matcher.append(has_matcher)
    if not parsed_ok or not destinations:
        return findings, False, None
    return findings, True, {
        "type": kind,
        "key": key,
        "consistent_hashing": kind.startswith("consistentHashing"),
        "has_destination_matchers": any(dest_has_matcher),
        "destination_count": len(destinations),
    }


def audit_relay_route(
    route: Any, index: int
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    findings: List[Dict[str, Any]] = []
    prefix = "route[{}]".format(index)
    if not isinstance(route, dict):
        findings.append(finding(prefix, "rejected", "route must be a TOML table", error="relay.invalid-route"))
        return findings, None
    route = lower_keys(route)
    kind = route.get("type")
    key = route.get("key", "")
    if not isinstance(kind, str) or kind not in RELAY_ROUTE_TYPES:
        detail = 'route "{}": unsupported route type "{}"'.format(key, kind if kind is not None else "")
        findings.append(finding("{}.type".format(prefix), "rejected", detail, error="relay.unsupported.route-type"))
        for name, value in route.items():
            if name == "type":
                continue
            findings.append(
                finding(
                    "{}.{}".format(prefix, name),
                    "rejected",
                    "route is rejected: unsupported type {!r}".format(kind),
                    value=describe_value(value),
                    error="relay.unsupported.route-type",
                )
            )
        return findings, None
    is_grafana = kind == "grafanaNet"
    is_hash = kind in ("consistentHashing", "consistentHashing-v2")
    destinations: List[Tuple[bool, bool]] = []  # (ok, has_matcher)
    for name, value in route.items():
        path = "{}.{}".format(prefix, name)
        if name in ("key", "type"):
            findings.append(finding(path, "accepted", "route {}".format(kind), value=describe_value(value)))
        elif name in RELAY_MATCHER_KEYS:
            findings.append(finding(path, "accepted", "route matcher", value=describe_value(value)))
        elif name == "spool":
            if is_grafana:
                findings.append(
                    finding(
                        path,
                        "inert",
                        "accepted and ignored for grafanaNet, same as upstream",
                        value=describe_value(value),
                    )
                )
            else:
                findings.append(
                    finding(
                        path,
                        "inert",
                        "route-level spool is only read for grafanaNet; set spool=true on each destination",
                        value=describe_value(value),
                    )
                )
        elif name == "destinations":
            if is_grafana:
                findings.append(
                    finding(
                        path,
                        "inert",
                        "destinations are ignored on grafanaNet routes",
                        value=describe_value(value),
                    )
                )
                continue
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                findings.append(
                    finding(path, "rejected", "destinations must be a list of strings", error="relay.invalid-route")
                )
                continue
            for dest_index, dest in enumerate(value):
                dest_findings, has_matcher = audit_relay_destination(
                    dest, "{}.destinations[{}]".format(prefix, dest_index)
                )
                findings.extend(dest_findings)
                # has_matcher is True only when the destination parsed and had matcher options
                failed = any(item["status"] == "rejected" for item in dest_findings)
                destinations.append((not failed, bool(has_matcher)))
        elif name in RELAY_GRAFANA_KEYS:
            if is_grafana:
                findings.append(finding(path, "accepted", "grafanaNet option", value=describe_value(value)))
            else:
                findings.append(
                    finding(
                        path,
                        "inert",
                        "recognized route field, only used by grafanaNet routes",
                        value=describe_value(value),
                    )
                )
        elif name in RELAY_ROUTE_KEYS:
            findings.append(finding(path, "accepted", "route option", value=describe_value(value)))
        else:
            findings.append(
                finding(
                    path,
                    "rejected",
                    'unknown route option "{}" would be silently ignored by the relay parser'.format(name),
                    value=describe_value(value),
                    error="relay.unknown-route-option",
                )
            )
    if is_grafana:
        schemas = route.get("schemasfile", "")
        if not isinstance(schemas, str) or not schemas:
            findings.append(
                finding(
                    "{}.schemasfile".format(prefix),
                    "rejected",
                    'route "{}": invalid schemasFile: set it to the path of your storage-schemas.conf'.format(key),
                    error="relay.invalid-grafana-net",
                )
            )
        return findings, None
    if is_hash:
        if any(has_matcher for ok, has_matcher in destinations if ok):
            findings.append(
                finding(
                    "{}.destinations".format(prefix),
                    "rejected",
                    'route "{}": matchers are not allowed on hashed destinations'.format(key),
                    error="relay.invalid-route",
                )
            )
        if len(destinations) < 2:
            findings.append(
                finding(
                    "{}.destinations".format(prefix),
                    "rejected",
                    'route "{}": needs at least 2 destinations'.format(key),
                    error="relay.invalid-route",
                )
            )
    elif len(destinations) < 1:
        findings.append(
            finding(
                "{}.destinations".format(prefix),
                "rejected",
                'route "{}": needs at least 1 destination'.format(key),
                error="relay.invalid-route",
            )
        )
    return findings, None


def audit_relay(config: Dict[str, Any], path: str) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    cfg = lower_keys(config)
    has_instance = False
    for name, value in cfg.items():
        if name == "instance":
            has_instance = True
            if isinstance(value, str) and value:
                findings.append(finding(name, "accepted", "relay instance id", value=value))
            else:
                findings.append(
                    finding(
                        name,
                        "rejected",
                        "instance identifier cannot be empty",
                        error="relay.empty-instance",
                    )
                )
        elif name in ("listen_addr", "pickle_addr", "spool_dir"):
            findings.append(finding(name, "accepted", "relay setting", value=describe_value(value)))
        elif name in ("plain_read_timeout", "pickle_read_timeout"):
            if valid_duration(value):
                findings.append(finding(name, "accepted", "read timeout", value=describe_value(value)))
            else:
                findings.append(
                    finding(
                        name,
                        "rejected",
                        'invalid duration {!r}'.format(value),
                        error="relay.invalid-duration",
                    )
                )
        elif name == "validation_level_legacy":
            if value in ("strict", "medium", "none"):
                findings.append(finding(name, "accepted", "legacy validation level", value=describe_value(value)))
            else:
                findings.append(
                    finding(
                        name,
                        "rejected",
                        'unknown legacy validation level {!r}; expected strict, medium or none'.format(value),
                        error="relay.invalid-validation-level",
                    )
                )
        elif name == "validation_level_m20":
            if value in ("medium", "none"):
                findings.append(finding(name, "accepted", "M20 validation level", value=describe_value(value)))
            else:
                findings.append(
                    finding(
                        name,
                        "rejected",
                        'unknown M20 validation level {!r}; expected medium or none'.format(value),
                        error="relay.invalid-validation-level",
                    )
                )
        elif name == "validate_order":
            findings.append(finding(name, "accepted", "increasing-timestamp check", value=describe_value(value)))
        elif name == "prometheus_addr":
            detail = (
                "native Prometheus /metrics listener (additive extension)"
                if value
                else "native Prometheus listener disabled"
            )
            findings.append(finding(name, "accepted", detail, value=describe_value(value)))
        elif name in RELAY_TOP_INERT:
            if name in ("admin_addr", "http_addr") and not value:
                findings.append(finding(name, "accepted", "empty; interfaces not provided (ADR 0001)", value=""))
            else:
                findings.append(
                    finding(name, "inert", RELAY_TOP_INERT[name], value=describe_value(value))
                )
        elif name in ("blocklist", "blacklist"):
            if value:
                findings.append(
                    finding(
                        name,
                        "rejected",
                        "unsupported config: blocklist",
                        value=describe_value(value),
                        error="relay.unsupported.feature",
                    )
                )
            else:
                findings.append(finding(name, "accepted", "empty blocklist", value="[]"))
        elif name in ("aggregation", "rewriter"):
            if value:
                findings.append(
                    finding(
                        name,
                        "rejected",
                        "unsupported config: {}".format(name),
                        value=describe_value(value),
                        error="relay.unsupported.feature",
                    )
                )
            else:
                findings.append(finding(name, "accepted", "empty {}".format(name), value="[]"))
        elif name == "route":
            if not isinstance(value, list):
                findings.append(
                    finding(name, "rejected", "route must be an array of tables", error="relay.invalid-route")
                )
            else:
                for index, route in enumerate(value):
                    route_findings, _ = audit_relay_route(route, index)
                    findings.extend(route_findings)
        elif name == "amqp":
            if not isinstance(value, dict):
                findings.append(
                    finding(name, "rejected", "amqp must be a table", error="relay.invalid-config")
                )
                continue
            amqp = lower_keys(value)
            enabled = bool(amqp.get("amqp_enabled", False))
            for field, field_value in amqp.items():
                field_path = "amqp.{}".format(field)
                if field not in RELAY_AMQP_KEYS:
                    findings.append(
                        finding(
                            field_path,
                            "rejected",
                            'unknown AMQP option "{}" would be silently ignored by the relay parser'.format(field),
                            value=describe_value(field_value),
                            error="relay.unknown-option",
                        )
                    )
                elif field == "amqp_enabled" and enabled:
                    findings.append(
                        finding(
                            field_path,
                            "rejected",
                            "unsupported config: amqp",
                            value=describe_value(field_value),
                            error="relay.unsupported.feature",
                        )
                    )
                elif enabled:
                    findings.append(
                        finding(
                            field_path,
                            "rejected",
                            "unsupported config: amqp",
                            value=describe_value(field_value),
                            error="relay.unsupported.feature",
                        )
                    )
                elif field == "amqp_enabled":
                    findings.append(
                        finding(field_path, "accepted", "AMQP disabled", value=describe_value(field_value))
                    )
                else:
                    findings.append(
                        finding(
                            field_path,
                            "inert",
                            "AMQP is out of scope (ADR 0001); option only has meaning while amqp_enabled=true",
                            value=describe_value(field_value),
                        )
                    )
        elif name == "instrumentation":
            if not isinstance(value, dict):
                findings.append(
                    finding(name, "rejected", "instrumentation must be a table", error="relay.invalid-config")
                )
                continue
            inst = lower_keys(value)
            for field, field_value in inst.items():
                field_path = "instrumentation.{}".format(field)
                if field in ("graphite_addr", "graphite_interval"):
                    findings.append(
                        finding(
                            field_path,
                            "accepted",
                            "Graphite counter reporting",
                            value=describe_value(field_value),
                        )
                    )
                else:
                    findings.append(
                        finding(
                            field_path,
                            "rejected",
                            'unknown instrumentation option "{}" would be silently ignored by the relay parser'.format(field),
                            value=describe_value(field_value),
                            error="relay.unknown-option",
                        )
                    )
        elif name == "init":
            if not isinstance(value, dict):
                findings.append(
                    finding(name, "rejected", "init must be a table", error="relay.invalid-config")
                )
                continue
            init = lower_keys(value)
            for field, field_value in init.items():
                if field != "cmds":
                    findings.append(
                        finding(
                            "init.{}".format(field),
                            "rejected",
                            'unknown init option "{}" would be silently ignored by the relay parser'.format(field),
                            value=describe_value(field_value),
                            error="relay.unknown-option",
                        )
                    )
                    continue
                if not isinstance(field_value, list) or not all(isinstance(c, str) for c in field_value):
                    findings.append(
                        finding("init.cmds", "rejected", "init.cmds must be a list of strings", error="relay.invalid-config")
                    )
                    continue
                for cmd_index, command in enumerate(field_value):
                    cmd_findings, ok, route_info = validate_init_command(command, cmd_index)
                    findings.extend(cmd_findings)
                    if ok and route_info:
                        kind = route_info.get("type")
                        if kind and kind.startswith("consistentHashing"):
                            if route_info.get("has_destination_matchers"):
                                findings.append(
                                    finding(
                                        "init.cmds[{}].destinations".format(cmd_index),
                                        "rejected",
                                        'route "{}": matchers are not allowed on hashed destinations'.format(
                                            route_info.get("key", "")
                                        ),
                                        error="relay.invalid-route",
                                    )
                                )
                            if route_info.get("destination_count", 0) < 2:
                                findings.append(
                                    finding(
                                        "init.cmds[{}].destinations".format(cmd_index),
                                        "rejected",
                                        'route "{}": needs at least 2 destinations'.format(
                                            route_info.get("key", "")
                                        ),
                                        error="relay.invalid-route",
                                    )
                                )
                        elif route_info.get("destination_count", 0) < 1:
                            findings.append(
                                finding(
                                    "init.cmds[{}].destinations".format(cmd_index),
                                    "rejected",
                                    'route "{}": needs at least 1 destination'.format(route_info.get("key", "")),
                                    error="relay.invalid-route",
                                )
                            )
        else:
            findings.append(
                finding(
                    name,
                    "rejected",
                    'unknown option "{}" would be silently ignored by the relay parser; remove or rename it'.format(name),
                    value=describe_value(value),
                    error="relay.unknown-option",
                )
            )
    if not has_instance:
        findings.append(
            finding(
                "instance",
                "rejected",
                "instance identifier cannot be empty",
                error="relay.empty-instance",
            )
        )
    return findings


# ---------------------------------------------------------------------------
# go-carbon-rs audit
# ---------------------------------------------------------------------------

GOCARBON_TYPED_SECTIONS: Dict[str, Tuple[str, ...]] = {
    "common": (
        "user",
        "logfile",
        "log-level",
        "graph-prefix",
        "metric-interval",
        "metric-endpoint",
        "max-cpu",
    ),
    "whisper": (
        "data-dir",
        "schemas-file",
        "aggregation-file",
        "quotas-file",
        "workers",
        "max-updates-per-second",
        "sparse-create",
        "physical-size-factor",
        "flock",
        "compressed",
        "enabled",
        "hash-filenames",
        "remove-empty-file",
        "online-migration",
        "online-migration-rate",
        "online-migration-global-scope",
    ),
    "cache": ("max-size", "write-strategy", "bloom-size"),
    "udp": ("listen", "enabled", "buffer-size"),
    "tcp": ("listen", "enabled", "buffer-size", "compression"),
    "pickle": ("listen", "max-message-size", "enabled", "buffer-size"),
    "tags": (
        "enabled",
        "tagdb-url",
        "tagdb-timeout",
        "tagdb-chunk-size",
        "tagdb-update-interval",
        "local-dir",
    ),
    "pprof": ("listen", "enabled"),
    "prometheus": ("enabled", "endpoint", "labels", "listen"),
    "clickhouse": (
        "url",
        "database",
        "table",
        "user",
        "password",
        "batch-size",
        "flush-interval",
        "timeout",
        "connect-retries",
        "connect-retry-interval",
        "ttl",
        "auto-migrate",
    ),
}

GOCARBON_TYPES: Dict[str, Dict[str, str]] = {
    "common": {
        "user": "str",
        "logfile": "str",
        "log-level": "str",
        "graph-prefix": "str",
        "metric-interval": "str",
        "metric-endpoint": "str",
        "max-cpu": "int",
    },
    "whisper": {
        "data-dir": "str",
        "schemas-file": "str",
        "aggregation-file": "str",
        "quotas-file": "str",
        "workers": "int",
        "max-updates-per-second": "int",
        "sparse-create": "bool",
        "physical-size-factor": "number",
        "flock": "bool",
        "compressed": "bool",
        "enabled": "bool",
        "hash-filenames": "bool",
        "remove-empty-file": "bool",
        "online-migration": "bool",
        "online-migration-rate": "int",
        "online-migration-global-scope": "str",
    },
    "cache": {"max-size": "int", "write-strategy": "str", "bloom-size": "int"},
    "udp": {"listen": "str", "enabled": "bool", "buffer-size": "int"},
    "tcp": {"listen": "str", "enabled": "bool", "buffer-size": "int", "compression": "str"},
    "pickle": {
        "listen": "str",
        "max-message-size": "int",
        "enabled": "bool",
        "buffer-size": "int",
    },
    "tags": {
        "enabled": "bool",
        "tagdb-url": "str",
        "tagdb-timeout": "str",
        "tagdb-chunk-size": "int",
        "tagdb-update-interval": "int",
        "local-dir": "str",
    },
    "pprof": {"listen": "str", "enabled": "bool"},
    "prometheus": {
        "enabled": "bool",
        "endpoint": "str",
        "labels": "dict",
        "listen": "str",
    },
    "clickhouse": {
        "url": "str",
        "database": "str",
        "table": "str",
        "user": "str",
        "password": "str",
        "batch-size": "int",
        "flush-interval": "str",
        "timeout": "str",
        "connect-retries": "int",
        "connect-retry-interval": "str",
        "ttl": "str",
        "auto-migrate": "bool",
    },
}

GOCARBON_SECTION_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "common": {"metric-endpoint": "local"},
    "whisper": {
        "data-dir": "/var/lib/graphite/whisper/",
        "schemas-file": "/etc/go-carbon/storage-schemas.conf",
        "aggregation-file": "",
        "quotas-file": "",
        "workers": 1,
        "max-updates-per-second": 0,
        "sparse-create": False,
        "physical-size-factor": 0.75,
        "flock": False,
        "compressed": False,
        "enabled": True,
        "hash-filenames": True,
        "remove-empty-file": False,
        "online-migration": False,
        "online-migration-rate": 5,
        "online-migration-global-scope": "",
    },
    "cache": {"max-size": 1000000, "write-strategy": "max", "bloom-size": 0},
    "udp": {"listen": ":2003", "enabled": True, "buffer-size": 0},
    "tcp": {"listen": ":2003", "enabled": True, "buffer-size": 0, "compression": ""},
    "pickle": {"listen": ":2004", "max-message-size": 67108864, "enabled": True, "buffer-size": 0},
    "tags": {
        "enabled": False,
        "tagdb-url": "http://127.0.0.1:8000",
        "tagdb-timeout": "1s",
        "tagdb-chunk-size": 32,
        "tagdb-update-interval": 100,
        "local-dir": "/var/lib/graphite/tagging/",
    },
    "pprof": {"listen": "127.0.0.1:7007", "enabled": False},
    "prometheus": {"enabled": False, "endpoint": "/metrics", "listen": None},
    "clickhouse": {
        "url": "http://127.0.0.1:8123",
        "database": "graphite",
        "table": "metrics",
        "user": None,
        "password": None,
        "batch-size": 5000,
        "flush-interval": "1s",
        "timeout": "10s",
        "connect-retries": 10,
        "connect-retry-interval": "1s",
        "ttl": "0s",
        "auto-migrate": True,
    },
}

GOCARBON_OPEN_SECTIONS = {"carbonlink", "grpc", "carbonserver", "dump", "logging", "tracing"}
GOCARBON_TOP_SECTIONS = set(GOCARBON_TYPED_SECTIONS) | GOCARBON_OPEN_SECTIONS | {"receiver"}

# go-carbon v0.19.1 has no [persister] section and no metric-name rewriter
# configuration; go-carbon-rs rejects these top-level keys by name (ADR 0001).
GOCARBON_NAMED_UNSUPPORTED_SECTIONS = {
    "persister": (
        "unsupported section: go-carbon v0.19.1 has no [persister] section; "
        "Whisper persister options live under [whisper] and are excluded under "
        "the ClickHouse sink (go-carbon-rs ADR 0001)"
    ),
    "rewriter": (
        "unsupported section: go-carbon v0.19.1 has no metric-name rewriter "
        "configuration; rewriters are excluded (go-carbon-rs ADR 0001)"
    ),
    "rewriters": (
        "unsupported section: go-carbon v0.19.1 has no metric-name rewriter "
        "configuration; rewriters are excluded (go-carbon-rs ADR 0001)"
    ),
}


def gocarbon_ident(value: Any) -> bool:
    return isinstance(value, str) and bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", value))


def gocarbon_listen(value: Any) -> bool:
    if not isinstance(value, str) or ":" not in value:
        return False
    _, _, port = value.rpartition(":")
    return bool(port) and port.isdigit() and 0 <= int(port) <= 65535


def gocarbon_kind_ok(kind: str, value: Any) -> bool:
    if kind == "str":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "dict":
        return isinstance(value, dict)
    return True


def gocarbon_kind_name(kind: str) -> str:
    return {
        "str": "a string",
        "bool": "a boolean",
        "int": "a non-negative integer",
        "number": "a number",
        "dict": "a table",
    }.get(kind, kind)


def audit_gocarbon(config: Dict[str, Any], path: str) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []

    def add(option: str, status: str, detail: str, error: Optional[str] = None, value: Any = None) -> None:
        findings.append(finding(option, status, detail, error=error, value=value))

    for section, raw_value in config.items():
        if section in GOCARBON_NAMED_UNSUPPORTED_SECTIONS:
            add(
                section,
                "rejected",
                GOCARBON_NAMED_UNSUPPORTED_SECTIONS[section],
                error="go-carbon.rejected.{}".format(section),
            )
            continue
        if section not in GOCARBON_TOP_SECTIONS:
            add(
                section,
                "rejected",
                'unknown section "[{}]"; go-carbon-rs parses TOML with deny_unknown_fields'.format(section),
                error="go-carbon.unknown-section",
            )
            continue
        if section == "logging":
            entries = raw_value if isinstance(raw_value, list) else [raw_value]
            if not entries:
                add("logging", "accepted", "empty logging array", value="[]")
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    add(
                        "logging[{}]".format(index),
                        "rejected",
                        "logging entry must be a table",
                        error="go-carbon.invalid-config",
                    )
                    continue
                for key, value in entry.items():
                    add(
                        "logging.{}.{}".format(index, key),
                        "inert",
                        "accepted; log output configuration is not applied (go-carbon-rs logs to stderr) and emits a named warning",
                        value=describe_value(value),
                    )
            continue
        if section == "receiver":
            if not isinstance(raw_value, dict):
                add("receiver", "rejected", "receiver must be a table", error="go-carbon.invalid-config")
                continue
            for name, raw in raw_value.items():
                prefix = "receiver.{}".format(name)
                if not name:
                    add(prefix, "rejected", "receiver name must not be empty", error="go-carbon.invalid-config")
                    continue
                if not isinstance(raw, dict):
                    add(prefix, "rejected", "receiver must be a table", error="go-carbon.invalid-config")
                    continue
                protocol = raw.get("protocol")
                enabled = raw.get("enabled", True)
                if not isinstance(enabled, bool):
                    add(
                        "{}.enabled".format(prefix),
                        "rejected",
                        "must be a boolean",
                        error="go-carbon.invalid-type",
                        value=describe_value(enabled),
                    )
                    enabled = False
                if protocol is None:
                    add("{}.protocol".format(prefix), "rejected", "protocol is required", error="go-carbon.rejected.receiver")
                    continue
                if not isinstance(protocol, str):
                    add("{}.protocol".format(prefix), "rejected", "protocol must be a string", error="go-carbon.rejected.receiver")
                    continue
                protocol_key = protocol.lower()
                if protocol_key not in ("tcp", "udp", "pickle"):
                    if enabled is True:
                        add(
                            "{}.protocol".format(prefix),
                            "rejected",
                            'unsupported setting ({!r}); only tcp, udp, and pickle receivers are supported'.format(protocol),
                            error="go-carbon.rejected.receiver",
                        )
                    else:
                        add("{}.protocol".format(prefix), "inert", "disabled receiver; protocol is ignored", value=protocol)
                    continue
                allowed = {
                    "tcp": {"protocol", "enabled", "listen", "buffer-size", "compression"},
                    "udp": {"protocol", "enabled", "listen", "buffer-size", "log-incomplete"},
                    "pickle": {"protocol", "enabled", "listen", "max-message-size", "buffer-size"},
                }[protocol_key]
                receiver_types = {
                    "protocol": "str",
                    "enabled": "bool",
                    "listen": "str",
                    "buffer-size": "int",
                    "max-message-size": "int",
                    "compression": "str",
                    "log-incomplete": "bool",
                }
                for key, value in raw.items():
                    key_path = "{}.{}".format(prefix, key)
                    if key not in allowed:
                        add(
                            key_path,
                            "rejected",
                            "unknown field `{}` in receiver.{}".format(key, name),
                            error="go-carbon.unknown-key",
                            value=describe_value(value),
                        )
                    elif key in receiver_types and not gocarbon_kind_ok(receiver_types[key], value):
                        add(
                            key_path,
                            "rejected",
                            "expected {} for receiver.{}.{}, got {}".format(
                                gocarbon_kind_name(receiver_types[key]),
                                name,
                                key,
                                type(value).__name__,
                            ),
                            error="go-carbon.invalid-type",
                            value=describe_value(value),
                        )
                    elif key == "protocol":
                        add(key_path, "accepted", "receiver protocol", value=protocol)
                    elif key == "compression":
                        if value:
                            if enabled:
                                add(
                                    key_path,
                                    "rejected",
                                    'unsupported setting ({!r}); compressed TCP input is out of scope'.format(value),
                                    error="go-carbon.rejected.receiver",
                                )
                            else:
                                add(
                                    key_path,
                                    "inert",
                                    "receiver is disabled; compression is ignored",
                                    value=describe_value(value),
                                )
                        else:
                            add(key_path, "accepted", "no compression", value="")
                    elif key == "enabled":
                        add(key_path, "accepted", "receiver enabled flag", value=describe_value(value))
                    else:
                        add(key_path, "accepted", "receiver option", value=describe_value(value))
                if enabled is True:
                    listen = raw.get("listen", GOCARBON_SECTION_DEFAULTS[protocol_key]["listen"])
                    if not gocarbon_listen(listen):
                        add(
                            "{}.listen".format(prefix),
                            "rejected",
                            "{!r} must be host:port or :port with a valid port".format(listen),
                            error="go-carbon.rejected.listen",
                        )
            continue
        if section in GOCARBON_OPEN_SECTIONS:
            if not isinstance(raw_value, dict):
                add(
                    section,
                    "rejected",
                    "section [{}] must be a table".format(section),
                    error="go-carbon.invalid-config",
                )
                continue
            if section == "carbonserver":
                entries = raw_value
                if not entries:
                    add("carbonserver", "inert", "empty carbonserver section", value="{}")
                if "enabled" in entries and not isinstance(entries["enabled"], bool):
                    add(
                        "carbonserver.enabled",
                        "rejected",
                        "must be a boolean",
                        error="go-carbon.invalid-type",
                        value=describe_value(entries["enabled"]),
                    )
                    entries = {k: v for k, v in entries.items() if k != "enabled"}
                for key, value in entries.items():
                    add(
                        "carbonserver.{}".format(key),
                        "mapped",
                        "accepted for starter-config compatibility but not served; Graphite query/render is provided by graphite-api (BRO-4); enabled=true emits a named warning (go-carbon-rs ADR 0001)",
                        value=describe_value(value),
                    )
                continue
            if section == "dump":
                entries = raw_value
                for key, value in entries.items():
                    add(
                        "dump.{}".format(key),
                        "inert",
                        "accepted; dump/restore is not implemented by this slice; enabled=true emits a named warning tracking BRO-35 (go-carbon-rs ADR 0001)",
                        value=describe_value(value),
                    )
                continue
            entries = raw_value
            enabled = entries.get("enabled", False)
            for key, value in entries.items():
                key_path = "{}.{}".format(section, key)
                if key == "enabled" and value is True:
                    add(
                        key_path,
                        "rejected",
                        "unsupported setting (true; this section is out of scope for the ingestion slice)",
                        error="go-carbon.rejected.{}.enabled".format(section),
                        value="true",
                    )
                elif key == "enabled" and not isinstance(value, bool):
                    add(
                        key_path,
                        "rejected",
                        "must be a boolean",
                        error="go-carbon.rejected.{}.enabled".format(section),
                        value=describe_value(value),
                    )
                elif enabled:
                    add(
                        key_path,
                        "rejected",
                        "unsupported setting (true; this section is out of scope for the ingestion slice)",
                        error="go-carbon.rejected.{}.enabled".format(section),
                        value=describe_value(value),
                    )
                else:
                    add(
                        key_path,
                        "inert",
                        "accepted while {}.enabled is false; this section is out of scope for the ingestion slice".format(
                            section
                        ),
                        value=describe_value(value),
                    )
            continue

        # Typed sections.
        if not isinstance(raw_value, dict):
            add(
                section,
                "rejected",
                "section [{}] must be a table".format(section),
                error="go-carbon.invalid-config",
            )
            continue
        allowed_keys = GOCARBON_TYPED_SECTIONS[section]
        values = dict(GOCARBON_SECTION_DEFAULTS[section])
        values.update(raw_value)
        for key, value in raw_value.items():
            option = "{}.{}".format(section, key)
            if key not in allowed_keys:
                add(
                    option,
                    "rejected",
                    "unknown field `{}` in section [{}]; go-carbon-rs rejects unknown keys (deny_unknown_fields)".format(
                        key, section
                    ),
                    error="go-carbon.unknown-key",
                    value=describe_value(value),
                )
                continue
            expected_kind = GOCARBON_TYPES.get(section, {}).get(key)
            if expected_kind and not gocarbon_kind_ok(expected_kind, value):
                add(
                    option,
                    "rejected",
                    "expected {} for {}.{}, got {}".format(
                        gocarbon_kind_name(expected_kind),
                        section,
                        key,
                        type(value).__name__,
                    ),
                    error="go-carbon.invalid-type",
                    value=describe_value(value),
                )
                continue
            if section == "common":
                if key == "metric-endpoint":
                    if value in ("", "local"):
                        add(
                            option,
                            "mapped",
                            "Graphite internal metric emission is not served; native /metrics is available through [prometheus]. "
                            "Only \"\" and \"local\" are accepted here",
                            value=value,
                        )
                    else:
                        add(
                            option,
                            "rejected",
                            'unsupported setting ({!r}; only "" and "local" are supported)'.format(value),
                            error="go-carbon.rejected.common.metric-endpoint",
                            value=value,
                        )
                elif key == "metric-interval":
                    if valid_duration(value):
                        add(option, "inert", "accepted for go-carbon compatibility; metrics use the [prometheus] endpoint", value=value)
                    else:
                        add(option, "rejected", "invalid duration {!r}".format(value), error="go-carbon.invalid-duration", value=value)
                else:
                    add(option, "inert", "accepted for go-carbon compatibility; this slice does not use it", value=value)
            elif section == "whisper":
                if key == "schemas-file":
                    if isinstance(value, str) and value:
                        add(option, "accepted", "retention schema file (read by go-carbon-rs)", value=value)
                    else:
                        add(option, "rejected", "must not be empty", error="go-carbon.rejected.whisper.schemas-file", value=describe_value(value))
                elif key == "aggregation-file":
                    if value:
                        add(
                            option,
                            "accepted",
                            "parsed and applied to multi-archive rollups by go-carbon-rs (BRO-30 / DROP-STO-03)",
                            value=value,
                        )
                    else:
                        add(
                            option,
                            "accepted",
                            "empty aggregation-file; go-carbon default average/0.5 applies to rollups",
                            value="",
                        )
                elif key == "enabled":
                    if value is True:
                        add(option, "accepted", "required true; Whisper is replaced by ClickHouse", value="true")
                    else:
                        add(
                            option,
                            "rejected",
                            "unsupported setting (false; the ClickHouse sink replaces Whisper and cannot be disabled)",
                            error="go-carbon.rejected.whisper.enabled",
                            value=describe_value(value),
                        )
                elif key == "workers":
                    if isinstance(value, int) and value >= 1:
                        add(option, "inert", "accepted for compatibility; persister workers are unused with ClickHouse", value=str(value))
                    else:
                        add(
                            option,
                            "rejected",
                            "unsupported setting ({}; must be at least 1)".format(describe_value(value)),
                            error="go-carbon.rejected.whisper.workers",
                            value=describe_value(value),
                        )
                elif key == "quotas-file":
                    if value in ("", None):
                        add(option, "accepted", "quotas disabled", value="")
                    else:
                        add(
                            option,
                            "rejected",
                            "unsupported setting ({!r}; quotas are out of scope)".format(value),
                            error="go-carbon.rejected.whisper.quotas-file",
                            value=describe_value(value),
                        )
                elif key == "compressed":
                    if value is False:
                        add(option, "accepted", "compression disabled", value="false")
                    else:
                        add(
                            option,
                            "rejected",
                            "unsupported setting (true; Whisper compression does not apply to ClickHouse)",
                            error="go-carbon.rejected.whisper.compressed",
                            value=describe_value(value),
                        )
                elif key == "online-migration":
                    if value is False:
                        add(option, "accepted", "online migration disabled", value="false")
                    else:
                        add(
                            option,
                            "rejected",
                            "unsupported setting (true; Whisper file migration is out of scope)",
                            error="go-carbon.rejected.whisper.online-migration",
                            value=describe_value(value),
                        )
                else:
                    add(option, "inert", "parsed for compatibility; Whisper storage is replaced by ClickHouse", value=describe_value(value))
            elif section == "cache":
                if key == "write-strategy":
                    if value in ("max", "sorted", "noop"):
                        add(option, "accepted", "cache write strategy", value=value)
                    else:
                        add(
                            option,
                            "rejected",
                            'unknown strategy {!r}; support only "max", "sorted" or "noop"'.format(value),
                            error="go-carbon.rejected.cache.write-strategy",
                            value=describe_value(value),
                        )
                elif key == "bloom-size":
                    if value == 0:
                        add(option, "accepted", "bloom filter disabled", value="0")
                    else:
                        add(
                            option,
                            "rejected",
                            "unsupported setting ({}; bloom filter cache is out of scope)".format(describe_value(value)),
                            error="go-carbon.rejected.cache.bloom-size",
                            value=describe_value(value),
                        )
                else:
                    add(option, "accepted", "cache capacity", value=describe_value(value))
            elif section in ("tcp", "udp", "pickle"):
                if key == "compression":
                    if value:
                        if values.get("enabled", True):
                            add(
                                option,
                                "rejected",
                                "unsupported setting ({!r}; compressed TCP input is out of scope)".format(value),
                                error="go-carbon.rejected.tcp.compression",
                                value=describe_value(value),
                            )
                        else:
                            add(
                                option,
                                "inert",
                                "listener is disabled; compression is ignored",
                                value=describe_value(value),
                            )
                    else:
                        add(option, "accepted", "compression disabled", value="")
                elif key == "enabled":
                    add(option, "accepted", "listener enabled flag", value=describe_value(value))
                elif key == "listen":
                    if values.get("enabled", True) and not gocarbon_listen(value):
                        add(
                            option,
                            "rejected",
                            "{!r} must be host:port or :port with a valid port".format(value),
                            error="go-carbon.rejected.listen",
                            value=describe_value(value),
                        )
                    else:
                        add(option, "accepted", "listener address", value=value)
                else:
                    add(option, "accepted", "listener option", value=describe_value(value))
            elif section == "tags":
                if key == "enabled":
                    add(option, "accepted", "tagged metric normalization when true", value=describe_value(value))
                elif key == "tagdb-timeout":
                    if valid_duration(value):
                        add(option, "inert", "validated; no tagdb sync is performed by this slice and tags.enabled=true emits a named warning (go-carbon-rs ADR 0001)", value=value)
                    else:
                        add(option, "rejected", "invalid duration {!r}".format(value), error="go-carbon.invalid-duration", value=value)
                else:
                    add(option, "inert", "validated; no tagdb sync/fetch is performed by this slice and tags.enabled=true emits a named warning (go-carbon-rs ADR 0001)", value=describe_value(value))
            elif section == "pprof":
                if key == "enabled":
                    if value is True:
                        add(
                            option,
                            "rejected",
                            "unsupported setting (true; pprof endpoints are out of scope (its listen address hosts /metrics))",
                            error="go-carbon.rejected.pprof.enabled",
                            value="true",
                        )
                    else:
                        add(option, "accepted", "pprof disabled", value=describe_value(value))
                else:
                    add(option, "accepted", "fallback listen address for [prometheus]", value=value)
            elif section == "prometheus":
                if key == "endpoint":
                    add(option, "accepted", "Prometheus metrics path", value=value)
                elif key == "labels":
                    add(option, "accepted", "extra metric labels", value=describe_value(value))
                elif key == "listen":
                    add(option, "accepted", "Prometheus listener", value=value)
                else:
                    add(option, "accepted", "Prometheus enabled flag", value=describe_value(value))
            elif section == "clickhouse":
                if key == "url":
                    url = value if isinstance(value, str) else ""
                    trimmed = url.strip()
                    if not trimmed:
                        add(option, "rejected", "must not be empty", error="go-carbon.rejected.clickhouse.url", value=describe_value(value))
                    elif not trimmed.startswith("http://"):
                        add(
                            option,
                            "rejected",
                            "unsupported setting ({!r}; only plain http:// endpoints are supported)".format(trimmed),
                            error="go-carbon.rejected.clickhouse.url",
                            value=describe_value(value),
                        )
                    elif "?" in trimmed or "#" in trimmed:
                        add(option, "rejected", "must not contain a query string or fragment", error="go-carbon.rejected.clickhouse.url", value=describe_value(value))
                    elif "@" in trimmed.split("://", 1)[1].split("/", 1)[0]:
                        add(option, "rejected", "must not embed credentials; use clickhouse.user and clickhouse.password", error="go-carbon.rejected.clickhouse.url", value=describe_value(value))
                    else:
                        add(option, "accepted", "ClickHouse HTTP endpoint (storage mapping replaces Whisper)", value=url)
                elif key in ("database", "table"):
                    if gocarbon_ident(value):
                        add(option, "accepted", "ClickHouse identifier", value=value)
                    else:
                        add(
                            option,
                            "rejected",
                            "{!r} must be a plain ClickHouse identifier ([A-Za-z_][A-Za-z0-9_]*)".format(value),
                            error="go-carbon.rejected.clickhouse.{}".format(key),
                            value=describe_value(value),
                        )
                elif key in ("user", "password"):
                    add(option, "accepted", "optional ClickHouse credential", value=("<set>" if value else "<unset>"))
                elif key == "batch-size":
                    if isinstance(value, int) and value >= 1:
                        add(option, "accepted", "batch row limit", value=str(value))
                    else:
                        add(option, "rejected", "must be at least 1", error="go-carbon.rejected.clickhouse.batch-size", value=describe_value(value))
                elif key in ("flush-interval", "timeout", "connect-retry-interval"):
                    seconds = duration_seconds(value)
                    if seconds is None or seconds <= 0:
                        add(option, "rejected", "must be greater than zero", error="go-carbon.rejected.clickhouse.{}".format(key), value=describe_value(value))
                    else:
                        add(option, "accepted", "ClickHouse timing", value=value)
                elif key == "ttl":
                    seconds = duration_seconds(value)
                    if seconds is None or abs(seconds - round(seconds)) > 1e-9:
                        add(option, "rejected", "must be a whole number of seconds (or 0s)", error="go-carbon.rejected.clickhouse.ttl", value=describe_value(value))
                    else:
                        add(option, "accepted", "ClickHouse row TTL", value=value)
                elif key == "connect-retries":
                    add(option, "accepted", "ClickHouse connect retries", value=describe_value(value))
                else:
                    add(option, "accepted", "ClickHouse auto-migrate flag", value=describe_value(value))

    # Cross-key validations that depend on effective values.
    prometheus = dict(GOCARBON_SECTION_DEFAULTS["prometheus"])
    prometheus.update(config.get("prometheus", {}) if isinstance(config.get("prometheus"), dict) else {})
    if prometheus.get("enabled") is True:
        endpoint = prometheus.get("endpoint", "/metrics")
        if (
            not isinstance(endpoint, str)
            or not endpoint.startswith("/")
            or any(ch.isspace() for ch in endpoint)
            or "?" in endpoint
            or "#" in endpoint
        ):
            add(
                "prometheus.endpoint",
                "rejected",
                "must be an absolute path without whitespace, query, or fragment",
                error="go-carbon.rejected.prometheus.endpoint",
                value=describe_value(endpoint),
            )
        elif endpoint in ("/health", "/readyz"):
            add(
                "prometheus.endpoint",
                "rejected",
                "must not collide with the built-in /health or /readyz endpoint",
                error="go-carbon.rejected.prometheus.endpoint",
                value=endpoint,
            )
        pprof = dict(GOCARBON_SECTION_DEFAULTS["pprof"])
        pprof.update(config.get("pprof", {}) if isinstance(config.get("pprof"), dict) else {})
        listen = prometheus.get("listen") or pprof.get("listen")
        if not gocarbon_listen(listen):
            add(
                "prometheus.listen",
                "rejected",
                "{!r} must be host:port or :port with a valid port".format(listen),
                error="go-carbon.rejected.prometheus.listen",
                value=describe_value(listen),
            )
        labels = prometheus.get("labels") or {}
        reserved = {"protocol", "result", "reason", "le"}
        if isinstance(labels, dict):
            for label in labels:
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(label)):
                    add(
                        "prometheus.labels.{}".format(label),
                        "rejected",
                        "invalid label name {!r}".format(label),
                        error="go-carbon.rejected.prometheus.labels",
                        value=str(label),
                    )
                elif label in reserved:
                    add(
                        "prometheus.labels.{}".format(label),
                        "rejected",
                        "label {!r} collides with a built-in metric label".format(label),
                        error="go-carbon.rejected.prometheus.labels",
                        value=str(label),
                    )
    return findings


# ---------------------------------------------------------------------------
# graphite-api legacy YAML/Python audit
# ---------------------------------------------------------------------------

GRAPHITE_API_ENV = (
    "CLICKHOUSE_URL, CLICKHOUSE_DATABASE, CLICKHOUSE_TABLE, CLICKHOUSE_USER, "
    "CLICKHOUSE_PASSWORD, HTTP_ADDR, PROMETHEUS_ADDR, DEFAULT_STEP_SECONDS, "
    "MAX_RANGE_SECONDS, GRAPHITE_API_PROFILE"
)
GRAPHITE_API_MAPPED = {
    "max_range_seconds": ("MAX_RANGE_SECONDS", "api request range cap"),
    "default_step_seconds": ("DEFAULT_STEP_SECONDS", "default render step"),
    "profile": ("GRAPHITE_API_PROFILE", "movingAverage profile"),
    "graphite_api_profile": ("GRAPHITE_API_PROFILE", "movingAverage profile"),
    "http_addr": ("HTTP_ADDR", "HTTP listen address"),
    "bind_addr": ("HTTP_ADDR", "HTTP listen address"),
    "listen": ("HTTP_ADDR", "HTTP listen address"),
    "listen_addr": ("HTTP_ADDR", "HTTP listen address"),
    "prometheus_addr": ("PROMETHEUS_ADDR", "Prometheus listen address"),
    "metrics_addr": ("PROMETHEUS_ADDR", "Prometheus listen address"),
}
GRAPHITE_API_REJECTED_TOP = {
    "search_index": ("graphite-api.unsupported.search_index", "no local search index: series discovery is served from ClickHouse"),
    "time_zone": ("graphite-api.unsupported.time_zone", "graphite-api-rs renders in UTC; no time-zone setting is supported"),
    "carbon": ("graphite-api.unsupported.carbon", "carbonlink/carbon cache lookups are not implemented"),
    "sentry_dsn": ("graphite-api.unsupported.sentry_dsn", "Sentry integration is not implemented"),
    "allowed_origins": ("graphite-api.unsupported.allowed_origins", "CORS allow-list configuration is not parsed"),
    "cache": ("graphite-api.unsupported.cache", "graphite-api-rs has no response cache"),
    "statsd": ("graphite-api.unsupported.statsd", "statsd emission is not implemented; use Prometheus"),
    "render_errors": ("graphite-api.unsupported.render_errors", "legacy error-page option is not parsed"),
    "logging": ("graphite-api.unsupported.logging", "legacy logging configuration is not parsed; logs go to stderr"),
}
GRAPHITE_API_KNOWN_BUILTIN_FUNCTIONS = {
    "graphite_api.functions.SeriesFunctions",
    "graphite_api.functions.PieFunctions",
}
GRAPHITE_API_KNOWN_FINDERS = {
    "graphite_api.finders.whisper.WhisperFinder",
}


def audit_graphite_api(config: Any, path: str) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    findings.append(
        finding(
            "<config file>",
            "rejected",
            "graphite-api-rs does not parse legacy YAML/Python configuration files; GRAPHITE_API_CONFIG is rejected at startup. "
            "Configure with environment variables: {}".format(GRAPHITE_API_ENV),
            error="graphite-api.config-file-not-parsed",
            value=path,
        )
    )

    def mapping_finding(option: str, env: str, what: str, value: Any = None) -> None:
        if env.startswith("("):
            detail = "{} {}".format(env, what)
        else:
            detail = "use environment variable {} instead ({})".format(env, what)
        findings.append(
            finding(
                option,
                "mapped",
                detail,
                value=describe_value(value) if value is not None else None,
            )
        )

    def rejected(option: str, error: str, detail: str, value: Any = None) -> None:
        findings.append(
            finding(option, "rejected", detail, error=error, value=describe_value(value) if value is not None else None)
        )

    def walk(prefix: str, value: Any, top: str) -> None:
        if isinstance(value, dict):
            if not value:
                classify(prefix, {}, top)
                return
            for key, item in value.items():
                child = key if not prefix else "{}.{}".format(prefix, key)
                walk(child, item, top)
            return
        if isinstance(value, list):
            if not value:
                classify(prefix, [], top)
                return
            for index, item in enumerate(value):
                child = "{}[{}]".format(prefix, index)
                walk(child, item, top)
            return
        classify(prefix, value, top)

    def classify(option: str, value: Any, top: str) -> None:
        if top == "finders":
            if isinstance(value, str) and value in GRAPHITE_API_KNOWN_FINDERS:
                mapping_finding(
                    option,
                    "CLICKHOUSE_URL/CLICKHOUSE_DATABASE/CLICKHOUSE_TABLE",
                    "Whisper finder is replaced by ClickHouse storage",
                    value,
                )
            else:
                rejected(
                    option,
                    "graphite-api.unsupported.finder",
                    "only the WhisperFinder storage mapping to ClickHouse is available; custom finder {!r} is not supported".format(
                        value
                    ),
                    value,
                )
            return
        if top == "functions":
            if isinstance(value, str) and value in GRAPHITE_API_KNOWN_BUILTIN_FUNCTIONS:
                mapping_finding(
                    option,
                    "(built-in function set)",
                    "starter function set is built in; only the approved contract functions are implemented",
                    value,
                )
            else:
                rejected(
                    option,
                    "graphite-api.unsupported.functions",
                    "custom/module function {!r} is not loaded; graphite-api-rs implements a fixed starter function set".format(
                        value
                    ),
                    value,
                )
            return
        if top == "whisper":
            if option.startswith("whisper.directories"):
                mapping_finding(
                    option,
                    "CLICKHOUSE_URL/CLICKHOUSE_DATABASE/CLICKHOUSE_TABLE",
                    "Whisper directories are replaced by ClickHouse; plan backfill before cutover",
                    value,
                )
            else:
                rejected(
                    option,
                    "graphite-api.unsupported.whisper",
                    "Whisper storage options are not read by graphite-api-rs; configure ClickHouse instead",
                    value,
                )
            return
        if top == "carbon":
            rejected(
                option,
                "graphite-api.unsupported.carbon",
                "carbonlink/carbon cache lookups are not implemented",
                value,
            )
            return
        if top == "clickhouse" or option.startswith("clickhouse."):
            leaf = option.split(".", 1)[-1]
            env_map = {
                "url": "CLICKHOUSE_URL",
                "database": "CLICKHOUSE_DATABASE",
                "table": "CLICKHOUSE_TABLE",
                "user": "CLICKHOUSE_USER",
                "password": "CLICKHOUSE_PASSWORD",
            }
            if leaf in env_map:
                mapping_finding(option, env_map[leaf], "ClickHouse connection setting", value)
            else:
                rejected(
                    option,
                    "graphite-api.unsupported.clickhouse",
                    "unsupported ClickHouse setting; only url, database, table, user and password map to environment variables",
                    value,
                )
            return
        if top in GRAPHITE_API_MAPPED:
            env, what = GRAPHITE_API_MAPPED[top]
            mapping_finding(option, env, what, value)
            return
        if top in GRAPHITE_API_REJECTED_TOP:
            error, detail = GRAPHITE_API_REJECTED_TOP[top]
            rejected(option, error, detail, value)
            return
        rejected(
            option,
            "graphite-api.unknown-option",
            "legacy option {!r} has no graphite-api-rs equivalent; legacy config files are not parsed".format(option),
            value,
        )

    if not isinstance(config, dict):
        findings.append(
            finding(
                "<config>",
                "rejected",
                "legacy graphite-api configuration must be a YAML mapping",
                error="graphite-api.invalid-config",
            )
        )
        return findings
    for key, value in config.items():
        walk(str(key), value, str(key))
    return findings


# ---------------------------------------------------------------------------
# Dialect detection and CLI
# ---------------------------------------------------------------------------


def detect_kind(path: str, text: str) -> str:
    name = Path(path).name.lower()
    if name.endswith((".yaml", ".yml")) or "graphite-api" in name or "graphite_api" in name:
        return "graphite-api"
    if name.endswith(".py") and "graphite" in name:
        return "graphite-api"
    try:
        parsed = parse_toml(text)
    except ConfigSyntaxError:
        parsed = None
    if isinstance(parsed, dict):
        lowered = {str(k).lower() for k in parsed}
        if "route" in lowered or "listen_addr" in lowered or "spool_dir" in lowered or "instance" in lowered:
            if "common" not in lowered and "whisper" not in lowered and "clickhouse" not in lowered:
                return "relay"
        if "common" in lowered or "whisper" in lowered or "clickhouse" in lowered or "receiver" in lowered or "carbonserver" in lowered:
            return "go-carbon"
        if "instance" in lowered:
            return "relay"
    if text.lstrip().startswith(("{", "[")):
        return "graphite-api"
    return "relay"


def audit_file(path: Path, kind: str) -> Dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        return {
            "path": str(path),
            "kind": kind,
            "findings": [
                finding(
                    "<file>",
                    "rejected",
                    "cannot read {}: {}".format(path, error),
                    error="{}.io-error".format(kind),
                )
            ],
            "summary": summarize(
                [
                    finding(
                        "<file>",
                        "rejected",
                        "cannot read {}: {}".format(path, error),
                        error="{}.io-error".format(kind),
                    )
                ]
            ),
        }
    if kind == "graphite-api" and path.suffix == ".py":
        findings = [
            finding(
                "<config file>",
                "rejected",
                "graphite-api-rs does not parse legacy Python configuration files; GRAPHITE_API_CONFIG is rejected at startup. "
                "Configure with environment variables: {}".format(GRAPHITE_API_ENV),
                error="graphite-api.python-config-not-parsed",
                value=str(path),
            )
        ]
        return {"path": str(path), "kind": kind, "findings": findings, "summary": summarize(findings)}
    try:
        if kind == "graphite-api":
            data = parse_yaml(text)
            entries = audit_graphite_api(data, str(path))
        else:
            data = parse_toml(text)
            entries = audit_relay(data, str(path)) if kind == "relay" else audit_gocarbon(data, str(path))
    except ConfigSyntaxError as error:
        entries = [
            finding(
                "<parse>",
                "rejected",
                str(error),
                error="{}.parse-error".format(kind),
            )
        ]
    return {"path": str(path), "kind": kind, "findings": entries, "summary": summarize(entries)}


def render_text(results: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for result in results:
        status = "PASS" if result["summary"]["ok"] else "FAIL"
        lines.append("{} {} ({})".format(status, result["path"], result["kind"]))
        for item in result["findings"]:
            detail = item.get("detail", "")
            error = item.get("error")
            rendered = "  {:<8} {}{}{}".format(
                item["status"],
                item["option"],
                " — " if detail else "",
                detail,
            )
            if error:
                rendered += " [error: {}]".format(error)
            if "value" in item and item["option"] != "value":
                rendered += " (value: {})".format(describe_value(item["value"]))
            lines.append(rendered)
        summary = result["summary"]
        lines.append(
            "  summary: {} accepted, {} mapped, {} inert, {} rejected".format(
                summary["accepted"], summary["mapped"], summary["inert"], summary["rejected"]
            )
        )
    return "\n".join(lines)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit go-carbon, graphite-api and carbon-relay configs before cutover."
    )
    parser.add_argument("paths", nargs="+", help="configuration files to audit")
    parser.add_argument(
        "--kind",
        choices=("auto", "relay", "go-carbon", "graphite-api"),
        default="auto",
        help="configuration dialect (default: auto-detect)",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(list(argv) if argv is not None else None)

    results: List[Dict[str, Any]] = []
    for raw_path in args.paths:
        path = Path(raw_path)
        kind = args.kind
        if kind == "auto":
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                text = ""
            kind = detect_kind(raw_path, text)
        results.append(audit_file(path, kind))

    ok = all(result["summary"]["ok"] for result in results)
    if args.json:
        payload = {"schema": SCHEMA, "ok": ok, "results": results}
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render_text(results))
        print("RESULT: {}".format("PASS — no rejected options" if ok else "FAIL — rejected options found"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
