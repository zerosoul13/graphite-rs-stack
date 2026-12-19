from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_audit_module():
    path = ROOT / "scripts" / "audit_config.py"
    spec = importlib.util.spec_from_file_location("audit_config", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AUDIT = _load_audit_module()


def by_option(result):
    return {item["option"]: item for item in result["findings"]}


def errors_of(result):
    return [item.get("error") for item in result["findings"] if item["status"] == "rejected"]


def write_temp(directory, name, text):
    path = Path(directory) / name
    path.write_text(text, encoding="utf-8")
    return path


class StarterConfigAuditTests(unittest.TestCase):
    def test_relay_starter_config_passes_and_reports_inert_log_level(self):
        result = AUDIT.audit_file(ROOT / "deploy" / "carbon-relay" / "relay.ini", "relay")
        findings = by_option(result)
        self.assertTrue(result["summary"]["ok"])
        self.assertEqual(result["summary"]["rejected"], 0)
        self.assertEqual(findings["log_level"]["status"], "inert")
        self.assertEqual(findings["route[0].destinations[0].spool"]["status"], "accepted")
        self.assertEqual(findings["route[0].destinations[0].reconn"]["status"], "accepted")

    def test_go_carbon_starter_deploy_config_passes_with_mapped_sections(self):
        result = AUDIT.audit_file(ROOT / "deploy" / "go-carbon" / "go-carbon.conf", "go-carbon")
        findings = by_option(result)
        self.assertTrue(result["summary"]["ok"], errors_of(result))
        self.assertEqual(findings["clickhouse.url"]["status"], "accepted")
        self.assertEqual(findings["common.metric-endpoint"]["status"], "mapped")
        self.assertEqual(findings["carbonserver.enabled"]["status"], "mapped")
        self.assertEqual(findings["whisper.aggregation-file"]["status"], "accepted")
        self.assertEqual(findings["prometheus.enabled"]["status"], "accepted")

    def test_go_carbon_valid_fixture_passes(self):
        result = AUDIT.audit_file(ROOT / "signals" / "config-valid" / "go-carbon.conf", "go-carbon")
        self.assertTrue(result["summary"]["ok"], errors_of(result))
        self.assertGreater(result["summary"]["inert"], 0)

    def test_go_carbon_invalid_fixture_is_rejected_with_named_errors(self):
        result = AUDIT.audit_file(ROOT / "signals" / "config-invalid" / "go-carbon.conf", "go-carbon")
        findings = by_option(result)
        self.assertFalse(result["summary"]["ok"])
        self.assertEqual(findings["cache.write-strategy"]["status"], "rejected")
        self.assertIn("support only", findings["cache.write-strategy"]["detail"])
        self.assertIn("write-strategy", findings["cache.write-strategy"]["error"])
        self.assertEqual(findings["whisper.enabled"]["status"], "rejected")
        self.assertIn("cannot be disabled", findings["whisper.enabled"]["detail"])

    def test_auto_detection_matches_starter_configs(self):
        for path, expected in [
            (ROOT / "deploy" / "carbon-relay" / "relay.ini", "relay"),
            (ROOT / "deploy" / "go-carbon" / "go-carbon.conf", "go-carbon"),
            (ROOT / "cutover" / "fixtures" / "graphite-api.yaml", "graphite-api"),
        ]:
            text = path.read_text(encoding="utf-8")
            self.assertEqual(AUDIT.detect_kind(str(path), text), expected, str(path))


class MixedFixtureAuditTests(unittest.TestCase):
    def test_relay_mixed_fixture_reports_all_four_categories(self):
        result = AUDIT.audit_file(ROOT / "cutover" / "fixtures" / "relay-mixed.conf", "relay")
        findings = by_option(result)
        self.assertFalse(result["summary"]["ok"])
        for name in ("accepted", "mapped", "inert", "rejected"):
            self.assertIn(name, result["summary"])
        # accepted destination options and inert upstream options
        self.assertEqual(findings["route[0].destinations[0].spool"]["status"], "accepted")
        self.assertEqual(findings["route[0].destinations[0].spoolsleep"]["status"], "inert")
        self.assertEqual(findings["log_level"]["status"], "inert")
        self.assertEqual(findings["pid_file"]["status"], "inert")
        self.assertEqual(findings["admin_addr"]["status"], "inert")
        # named rejections
        self.assertEqual(findings["blocklist"]["status"], "rejected")
        self.assertEqual(findings["blocklist"]["error"], "relay.unsupported.feature")
        self.assertIn("unsupported config: blocklist", findings["blocklist"]["detail"])
        self.assertEqual(findings["route[1].type"]["error"], "relay.unsupported.route-type")
        self.assertEqual(findings["amqp.amqp_enabled"]["error"], "relay.unsupported.feature")

    def test_go_carbon_mixed_fixture_reports_mapped_inert_and_rejected(self):
        result = AUDIT.audit_file(ROOT / "cutover" / "fixtures" / "go-carbon-mixed.toml", "go-carbon")
        findings = by_option(result)
        self.assertFalse(result["summary"]["ok"])
        self.assertEqual(findings["common.metric-endpoint"]["status"], "mapped")
        self.assertEqual(findings["carbonserver.enabled"]["status"], "mapped")
        self.assertEqual(findings["whisper.aggregation-file"]["status"], "accepted")
        self.assertEqual(findings["whisper.compressed"]["error"], "go-carbon.rejected.whisper.compressed")
        self.assertEqual(findings["cache.write-strategy"]["error"], "go-carbon.rejected.cache.write-strategy")
        self.assertEqual(findings["cache.bloom-size"]["error"], "go-carbon.rejected.cache.bloom-size")
        self.assertEqual(findings["tcp.compression"]["error"], "go-carbon.rejected.tcp.compression")
        self.assertEqual(findings["unknown-section"]["error"], "go-carbon.unknown-section")

    def test_graphite_api_legacy_fixture_maps_env_and_rejects_unsupported(self):
        result = AUDIT.audit_file(ROOT / "cutover" / "fixtures" / "graphite-api.yaml", "graphite-api")
        findings = by_option(result)
        self.assertFalse(result["summary"]["ok"])
        self.assertEqual(findings["<config file>"]["error"], "graphite-api.config-file-not-parsed")
        self.assertEqual(findings["finders[0]"]["status"], "mapped")
        self.assertIn("CLICKHOUSE_URL", findings["finders[0]"]["detail"])
        self.assertEqual(findings["max_range_seconds"]["status"], "mapped")
        self.assertIn("MAX_RANGE_SECONDS", findings["max_range_seconds"]["detail"])
        self.assertEqual(findings["http_addr"]["status"], "mapped")
        self.assertEqual(findings["prometheus_addr"]["status"], "mapped")
        self.assertEqual(findings["time_zone"]["error"], "graphite-api.unsupported.time_zone")
        self.assertEqual(findings["cache.type"]["error"], "graphite-api.unsupported.cache")
        self.assertEqual(findings["statsd.host"]["error"], "graphite-api.unsupported.statsd")
        self.assertEqual(findings["allowed_origins[0]"]["error"], "graphite-api.unsupported.allowed_origins")


class RelayRuleTests(unittest.TestCase):
    def test_unknown_option_destination_option_and_matcher_rules(self):
        text = """instance = "a"
unknown_top = 1
[[route]]
key = "r"
type = "consistentHashing"
destinations = [
  "a:2003 prefix=x",
  "b:2003",
]
[[route]]
key = "s"
type = "sendAllMatch"
destinations = ["a:2003 nonsense=1 bogus"]
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "relay.conf", text)
            result = AUDIT.audit_file(path, "relay")
        findings = by_option(result)
        self.assertEqual(findings["unknown_top"]["error"], "relay.unknown-option")
        hashed = [item for item in result["findings"] if item["option"] == "route[0].destinations" and item["status"] == "rejected"]
        self.assertTrue(hashed, result["findings"])
        self.assertIn("matchers are not allowed", hashed[0]["detail"])
        self.assertEqual(findings["route[1].destinations[0].nonsense"]["error"], "relay.unsupported.destination-option")
        self.assertEqual(findings["route[1].destinations[0].bogus"]["error"], "relay.invalid-destination")

    def test_grafana_net_requires_schemas_file_and_ignores_spool(self):
        text = """instance = "a"
[[route]]
key = "cloud"
type = "grafanaNet"
addr = "http://example.test/metrics"
apikey = "key"
spool = true
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "relay.conf", text)
            result = AUDIT.audit_file(path, "relay")
        findings = by_option(result)
        self.assertEqual(findings["route[0].spool"]["status"], "inert")
        self.assertEqual(findings["route[0].schemasfile"]["status"], "rejected")
        self.assertEqual(findings["route[0].schemasfile"]["error"], "relay.invalid-grafana-net")

    def test_init_addroute_is_accepted_and_unsupported_commands_rejected(self):
        text = """instance = "a"
[init]
cmds = [
  "addRoute sendAllMatch carbon-tagger sub==  127.0.0.1:2006 spool=true",
  "addBlock prefix collectd.localhost",
]
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "relay.conf", text)
            result = AUDIT.audit_file(path, "relay")
        findings = by_option(result)
        self.assertEqual(findings["init.cmds[0]"]["status"], "accepted")
        self.assertEqual(findings["init.cmds[0].destinations[0].spool"]["status"], "accepted")
        self.assertEqual(findings["init.cmds[1]"]["status"], "rejected")
        self.assertEqual(findings["init.cmds[1]"]["error"], "relay.unsupported.init-command")

    def test_empty_instance_and_invalid_validation_level_rejected(self):
        text = """instance = ""
validation_level_legacy = "paranoid"
validation_level_m20 = "strict"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "relay.conf", text)
            result = AUDIT.audit_file(path, "relay")
        findings = by_option(result)
        self.assertEqual(findings["instance"]["error"], "relay.empty-instance")
        self.assertEqual(findings["validation_level_legacy"]["error"], "relay.invalid-validation-level")
        self.assertEqual(findings["validation_level_m20"]["error"], "relay.invalid-validation-level")

    def test_parse_error_is_reported_not_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "relay.conf", 'instance = "a"\nroute = [\n')
            result = AUDIT.audit_file(path, "relay")
        self.assertFalse(result["summary"]["ok"])
        self.assertEqual(result["findings"][0]["error"], "relay.parse-error")

    def test_grafana_net_api_key_is_redacted_in_output(self):
        text = """instance = "a"
[[route]]
key = "cloud"
type = "grafanaNet"
addr = "http://example.test/metrics"
apikey = "super-secret-key"
schemasFile = "/tmp/schemas.conf"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "relay.conf", text)
            result = AUDIT.audit_file(path, "relay")
        rendered = json.dumps(result)
        self.assertNotIn("super-secret-key", rendered)
        self.assertIn("<redacted>", rendered)
        findings = by_option(result)
        self.assertEqual(findings["route[0].apikey"]["status"], "accepted")


class GoCarbonRuleTests(unittest.TestCase):
    def test_out_of_scope_sections_and_invalid_values_are_named(self):
        text = """[common]
metric-endpoint = "tcp://graphite:2003"
[whisper]
schemas-file = ""
[cache]
write-strategy = "sorted"
[tags]
enabled = true
[carbonlink]
enabled = true
[grpc]
enabled = false
[pprof]
listen = "127.0.0.1:7007"
enabled = true
[clickhouse]
url = "https://clickhouse:8443"
database = "bad-name"
table = "metrics"
batch-size = 0
flush-interval = "0s"
ttl = "1.5s"
[receiver.fast]
protocol = "kafka"
enabled = true
[receiver.zstd]
protocol = "tcp"
listen = "127.0.0.1:2005"
compression = "zstd"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "go-carbon.conf", text)
            result = AUDIT.audit_file(path, "go-carbon")
        findings = by_option(result)
        self.assertEqual(findings["common.metric-endpoint"]["error"], "go-carbon.rejected.common.metric-endpoint")
        self.assertEqual(findings["whisper.schemas-file"]["error"], "go-carbon.rejected.whisper.schemas-file")
        self.assertEqual(findings["cache.write-strategy"]["status"], "accepted")
        self.assertEqual(findings["tags.enabled"]["status"], "accepted")
        self.assertEqual(findings["carbonlink.enabled"]["error"], "go-carbon.rejected.carbonlink.enabled")
        self.assertEqual(findings["grpc.enabled"]["status"], "inert")
        self.assertEqual(findings["pprof.enabled"]["error"], "go-carbon.rejected.pprof.enabled")
        self.assertEqual(findings["clickhouse.url"]["error"], "go-carbon.rejected.clickhouse.url")
        self.assertEqual(findings["clickhouse.database"]["error"], "go-carbon.rejected.clickhouse.database")
        self.assertEqual(findings["clickhouse.batch-size"]["error"], "go-carbon.rejected.clickhouse.batch-size")
        self.assertEqual(findings["clickhouse.flush-interval"]["error"], "go-carbon.rejected.clickhouse.flush-interval")
        self.assertEqual(findings["clickhouse.ttl"]["error"], "go-carbon.rejected.clickhouse.ttl")
        self.assertEqual(findings["receiver.fast.protocol"]["error"], "go-carbon.rejected.receiver")
        self.assertEqual(findings["receiver.zstd.compression"]["error"], "go-carbon.rejected.receiver")

    def test_unknown_keys_and_prometheus_validation(self):
        text = """[common]
mystery = 1
[prometheus]
enabled = true
endpoint = "/readyz"
labels = { protocol = "x", bad-label = "y" }
[whisper]
flock = true
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "go-carbon.conf", text)
            result = AUDIT.audit_file(path, "go-carbon")
        self.assertFalse(result["summary"]["ok"])
        rejected = {(item["option"], item.get("error")) for item in result["findings"] if item["status"] == "rejected"}
        self.assertIn(("common.mystery", "go-carbon.unknown-key"), rejected)
        self.assertIn(("prometheus.endpoint", "go-carbon.rejected.prometheus.endpoint"), rejected)
        self.assertIn(("prometheus.labels.protocol", "go-carbon.rejected.prometheus.labels"), rejected)
        self.assertIn(("prometheus.labels.bad-label", "go-carbon.rejected.prometheus.labels"), rejected)
        findings = by_option(result)
        self.assertEqual(findings["whisper.flock"]["status"], "inert")

    def test_wrong_types_and_bogus_ttl_are_rejected(self):
        text = """[whisper]
enabled = "yes"
[cache]
max-size = true
[clickhouse]
ttl = "bogus"
timeout = "10s"
[pickle]
max-message-size = -1
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "go-carbon.conf", text)
            result = AUDIT.audit_file(path, "go-carbon")
        findings = by_option(result)
        self.assertEqual(findings["whisper.enabled"]["error"], "go-carbon.invalid-type")
        self.assertEqual(findings["cache.max-size"]["error"], "go-carbon.invalid-type")
        self.assertEqual(findings["clickhouse.ttl"]["error"], "go-carbon.rejected.clickhouse.ttl")
        self.assertEqual(findings["clickhouse.timeout"]["status"], "accepted")
        self.assertEqual(findings["pickle.max-message-size"]["error"], "go-carbon.invalid-type")

    def test_persister_and_rewriter_sections_are_rejected_by_name(self):
        text = """[persister]
enabled = false
[rewriter]
pattern = "old"
[[rewriters]]
name = "rename"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "go-carbon.conf", text)
            result = AUDIT.audit_file(path, "go-carbon")
        findings = by_option(result)
        for section in ("persister", "rewriter", "rewriters"):
            self.assertEqual(findings[section]["status"], "rejected")
            self.assertEqual(findings[section]["error"], "go-carbon.rejected.{}".format(section))
            self.assertIn("go-carbon v0.19.1", findings[section]["detail"])


class GraphiteApiRuleTests(unittest.TestCase):
    def test_python_config_and_yaml_parse_errors_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            py_path = write_temp(directory, "graphite-api.py", "CONFIG = {}\n")
            result = AUDIT.audit_file(py_path, "graphite-api")
            self.assertEqual(result["findings"][0]["error"], "graphite-api.python-config-not-parsed")
            bad_yaml = write_temp(directory, "graphite-api.yaml", "finders:\n\t- bad\n")
            result = AUDIT.audit_file(bad_yaml, "graphite-api")
            self.assertFalse(result["summary"]["ok"])
            self.assertEqual(result["findings"][0]["error"], "graphite-api.parse-error")

    def test_clickhouse_and_unknown_options(self):
        text = """clickhouse:
  url: http://clickhouse:8123
  database: graphite
  table: metrics
  magic: yes
custom_option: 1
"""
        with tempfile.TemporaryDirectory() as directory:
            path = write_temp(directory, "graphite-api.yaml", text)
            result = AUDIT.audit_file(path, "graphite-api")
        findings = by_option(result)
        self.assertEqual(findings["clickhouse.url"]["status"], "mapped")
        self.assertIn("CLICKHOUSE_URL", findings["clickhouse.url"]["detail"])
        self.assertEqual(findings["clickhouse.magic"]["error"], "graphite-api.unsupported.clickhouse")
        self.assertEqual(findings["custom_option"]["error"], "graphite-api.unknown-option")


class AuditCliTests(unittest.TestCase):
    def test_json_output_and_exit_codes(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = AUDIT.main(
                [str(ROOT / "deploy" / "carbon-relay" / "relay.ini"), "--json"]
            )
        self.assertEqual(code, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["schema"], AUDIT.SCHEMA)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["results"][0]["kind"], "relay")

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = AUDIT.main(
                [str(ROOT / "signals" / "config-invalid" / "go-carbon.conf"), "--json"]
            )
        self.assertEqual(code, 1)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["ok"])

    def test_human_output_lists_categories(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = AUDIT.main(
                [
                    str(ROOT / "cutover" / "fixtures" / "relay-mixed.conf"),
                    str(ROOT / "cutover" / "fixtures" / "graphite-api.yaml"),
                ]
            )
        text = output.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("summary:", text)
        self.assertIn("RESULT: FAIL", text)
        self.assertIn("inert", text)
        self.assertIn("mapped", text)
        self.assertIn("error:", text)


if __name__ == "__main__":
    unittest.main()
