"""Unit tests for the assessment manifest (aidrin.manifest).

The manifest is the hand-off point to REDI and SetGo, so these tests pin the
things a consumer relies on: the schema validates what we write, findings are
numbers only, a failed metric is visible, roles are never silently promoted to
"confirmed", and no cell value survives redaction.
"""

import contextlib
import io
import json
import math
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

if "pkg_resources" not in sys.modules:
    _pkg = types.ModuleType("pkg_resources")

    class _FakeDist:
        version = "0.0.0"

    _pkg.get_distribution = lambda _name: _FakeDist()
    sys.modules["pkg_resources"] = _pkg

from aidrin import manifest  # noqa: E402
from aidrin.telemetry import redaction  # noqa: E402

try:
    import jsonschema
except ImportError:  # validate_manifest falls back to a weaker check
    jsonschema = None

NOW = datetime(2026, 10, 14, 12, 0, 0, tzinfo=timezone.utc)

COMPLETENESS = {"Completeness scores": {"a": 1.0, "b": 0.5}, "Overall Completeness": 0.75}
OUTLIERS = {"Outlier scores": {"a": 0.1, "Overall outlier score": 0.05}}
CLASS_IMBALANCE = {"Imbalance degree": {"Imbalance Degree score": 0.93, "Description": "prose"}}
REPRESENTATION = {
    "Probability ratios": {
        "Column: 'race', Probability ratio for 'GroupX' to 'GroupY'": 3.0,
    },
    "Description": "prose",
}
DUPLICITY_BY_FEATURES = {
    "Duplicate count": 3,
    "Duplicate percentage": 30.0,
    "Total rows": 10,
    "Duplicate groups": [{"Feature values": {"ssn": "123-45-6789"}, "Row count": 3}],
}
FAILED = {"Error": "column 'zip' has value 90210 not found", "ErrorType": "KeyError"}


class ManifestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        pd.DataFrame({"a": [1, 2, 3], "b": [1.5, None, 2.5]}).to_csv(self.dir / "data.csv", index=False)

    def write_result(self, name, payload):
        (self.dir / name).write_text(json.dumps(payload))
        return name

    def plan(self, results, **extra):
        plan = {"dataset": {"path": "data.csv"}, "results": results}
        plan.update(extra)
        return plan

    def build(self, results, include_raw=False, **extra):
        return manifest.build_manifest(
            self.plan(results, **extra), base_dir=self.dir, include_raw=include_raw, now=NOW
        )


class TestDirectionTable(unittest.TestCase):
    def test_every_projected_key_has_a_direction(self):
        missing = [k for _, k in redaction.all_metric_keys() if k not in manifest.DIRECTION]
        self.assertEqual(missing, [], "add a direction for each new projected key")

    def test_values_are_the_three_allowed(self):
        allowed = {manifest.HIGHER, manifest.LOWER, manifest.INFO}
        self.assertTrue(set(manifest.DIRECTION.values()) <= allowed)
        self.assertTrue(set(manifest.COLUMN_DIRECTION.values()) <= allowed)

    def test_column_metrics_are_keyed_by_real_columns(self):
        # pair-keyed metrics would put "a vs b" or attribute values in `column`
        self.assertNotIn("correlations", manifest.COLUMN_DIRECTION)
        self.assertNotIn("representation_rate", manifest.COLUMN_DIRECTION)


@unittest.skipIf(jsonschema is None, "jsonschema not installed")
class TestSchema(unittest.TestCase):
    def test_schema_is_a_valid_json_schema(self):
        jsonschema.Draft202012Validator.check_schema(manifest.load_schema())


class TestBuild(ManifestCase):
    def test_built_manifest_validates(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}])
        self.assertEqual(manifest.validate_manifest(m), [])
        self.assertEqual(m["schema_version"], manifest.SCHEMA_VERSION)
        self.assertEqual(m["created_at"], "2026-10-14T12:00:00Z")

    def test_dataset_facts_come_from_the_parser(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}])
        ds = m["dataset"]
        self.assertEqual((ds["rows"], ds["columns"], ds["format"]), (3, 2, "csv"))
        self.assertEqual([c["name"] for c in ds["schema"]], ["a", "b"])
        self.assertTrue(Path(ds["path"]).is_absolute())

    def test_dataset_facts_from_plan_need_no_file(self):
        plan = {
            "dataset": {"path": "gone.csv", "rows": 9, "columns": 1, "schema": [{"name": "x", "dtype": "int64"}]},
            "results": [{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}],
        }
        m = manifest.build_manifest(plan, base_dir=self.dir, now=NOW)
        self.assertEqual(m["dataset"]["rows"], 9)

    def test_missing_dataset_without_facts_is_an_error(self):
        plan = {"dataset": {"path": "gone.csv"}, "results": [{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}]}
        with self.assertRaises(manifest.ManifestError):
            manifest.build_manifest(plan, base_dir=self.dir)

    def test_missing_result_file_is_an_error_not_a_partial_manifest(self):
        with self.assertRaises(manifest.ManifestError):
            self.build([{"file": "nope.json", "metric": "completeness"}])

    def test_plan_needs_results(self):
        with self.assertRaises(manifest.ManifestError):
            manifest.build_manifest({"dataset": {"path": "data.csv"}, "results": []}, base_dir=self.dir)

    def test_metric_name_normalised_and_category_filled(self):
        m = self.build([{"file": self.write_result("i.json", CLASS_IMBALANCE), "metric": "class_imbalance",
                         "args": {"target_column": "y"}}])
        entry = m["metrics"][0]
        self.assertEqual(entry["metric"], "class-imbalance")
        self.assertEqual(entry["category"], "fairness-and-bias")

    def test_paths_resolve_against_the_plan_directory(self):
        sub = self.dir / "sub"
        sub.mkdir()
        (sub / "c.json").write_text(json.dumps(COMPLETENESS))
        m = manifest.build_manifest(
            {"dataset": {"path": "../data.csv"}, "results": [{"file": "c.json", "metric": "completeness"}],
             "artifacts": {"report_md": "../REPORT.md"}},
            base_dir=sub, now=NOW,
        )
        self.assertEqual(m["dataset"]["path"], str((self.dir / "data.csv").resolve()))
        self.assertEqual(m["artifacts"]["report_md"], str((self.dir / "REPORT.md").resolve()))

    def test_source_path_recorded_for_derived_tables(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}])
        self.assertNotIn("source_path", m["dataset"])
        plan = self.plan([{"file": "c.json", "metric": "completeness"}])
        plan["dataset"]["source_path"] = "/data/original"
        m = manifest.build_manifest(plan, base_dir=self.dir, now=NOW)
        self.assertEqual(m["dataset"]["source_path"], "/data/original")


class TestFindings(ManifestCase):
    def findings(self, payload, metric, **kw):
        return self.build([{"file": self.write_result("r.json", payload), "metric": metric, **kw}])["findings"]

    def test_dataset_and_column_findings(self):
        f = self.findings(COMPLETENESS, "completeness")
        dataset = [x for x in f if x["scope"] == "dataset"]
        columns = {x["column"]: x for x in f if x["scope"] == "column"}
        self.assertEqual(dataset[0]["name"], "aidrin.quality.completeness")
        self.assertEqual(dataset[0]["value"], 0.75)
        self.assertEqual(dataset[0]["direction"], "higher_is_better")
        self.assertEqual(set(columns), {"a", "b"})
        self.assertEqual(columns["b"]["name"], "aidrin.column.completeness")
        self.assertEqual(columns["b"]["value"], 0.5)

    def test_aggregate_rows_are_not_columns(self):
        f = self.findings(OUTLIERS, "outliers")
        self.assertEqual([x["column"] for x in f if x["scope"] == "column"], ["a"])

    def test_values_are_finite_numbers_only(self):
        f = self.findings(CLASS_IMBALANCE, "class-imbalance", args={"target_column": "y"})
        for x in f:
            self.assertIsInstance(x["value"], (int, float))
            self.assertTrue(math.isfinite(x["value"]))
        self.assertEqual(f[0]["direction"], "lower_is_better")

    def test_nan_is_dropped_not_reported(self):
        f = self.findings({"Completeness scores": {"a": float("nan")}, "Overall Completeness": float("nan")}, "completeness")
        self.assertEqual(f, [])

    def test_pair_keyed_metric_yields_no_per_column_findings(self):
        f = self.findings(REPRESENTATION, "representation-rate", args={"columns": "race"})
        self.assertFalse([x for x in f if x["scope"] == "column"])

    def test_unknown_metric_has_no_findings_but_is_recorded(self):
        m = self.build([{"file": self.write_result("x.json", {"anything": 1}), "metric": "my-custom-thing"}])
        self.assertEqual(m["findings"], [])
        self.assertEqual(m["metrics"][0]["status"], "ok")
        self.assertNotIn("category", m["metrics"][0])


class TestFailedMetrics(ManifestCase):
    def test_error_result_is_status_error_with_no_findings(self):
        m = self.build([{"file": self.write_result("e.json", FAILED), "metric": "k-anonymity"}])
        entry = m["metrics"][0]
        self.assertEqual(entry["status"], "error")
        self.assertIsNone(entry["result"])
        self.assertEqual(entry["error"]["type"], "KeyError")
        self.assertEqual(m["findings"], [])
        self.assertEqual(manifest.validate_manifest(m), [])

    def test_error_message_is_redacted_by_default(self):
        m = self.build([{"file": self.write_result("e.json", FAILED), "metric": "k-anonymity"}])
        self.assertNotIn("90210", json.dumps(m))
        raw = self.build([{"file": "e.json", "metric": "k-anonymity"}], include_raw=True)
        self.assertIn("90210", raw["metrics"][0]["error"]["message"])


class TestRedaction(ManifestCase):
    def test_cell_values_do_not_reach_the_manifest(self):
        m = self.build([
            {"file": self.write_result("d.json", DUPLICITY_BY_FEATURES), "metric": "duplicity-by-features",
             "args": {"duplicate_columns": "ssn"}},
            {"file": self.write_result("r.json", REPRESENTATION), "metric": "representation-rate",
             "args": {"columns": "race"}},
        ])
        text = json.dumps(m)
        for leaked in ("123-45-6789", "GroupX", "GroupY"):
            self.assertNotIn(leaked, text)
        self.assertEqual(m["redaction"], "redacted")

    def test_counts_survive_redaction(self):
        m = self.build([{"file": self.write_result("d.json", DUPLICITY_BY_FEATURES), "metric": "duplicity-by-features",
                         "args": {"duplicate_columns": "ssn"}}])
        self.assertEqual(m["metrics"][0]["result"]["Duplicate count"], 3)

    def test_include_raw_keeps_the_payload_and_says_so(self):
        m = self.build([{"file": self.write_result("d.json", DUPLICITY_BY_FEATURES), "metric": "duplicity-by-features"}],
                       include_raw=True)
        self.assertEqual(m["redaction"], "raw")
        self.assertIn("123-45-6789", json.dumps(m))

    def test_probability_ratio_keys_are_value_keyed(self):
        out = redaction.redact_result("representation_rate", REPRESENTATION)
        self.assertEqual(out["Probability ratios"], {"__entries__": 1})


class TestRoles(ManifestCase):
    def test_inferred_from_arguments_and_never_confirmed(self):
        m = self.build([
            {"file": self.write_result("i.json", CLASS_IMBALANCE), "metric": "class-imbalance", "args": {"target_column": "y"}},
            {"file": "i.json", "metric": "k-anonymity", "args": {"quasi_identifiers": "zip, age"}},
            {"file": "i.json", "metric": "l-diversity", "args": {"sensitive_column": "dx", "quasi_identifiers": "age"}},
            {"file": "i.json", "metric": "null-count-trend", "args": {"batch_column": "grp", "target_columns": "t"}},
        ])
        roles = m["roles"]
        self.assertEqual(roles["target"], "y")
        self.assertEqual(roles["quasi_identifiers"], ["zip", "age"])
        self.assertEqual(roles["sensitive"], ["dx"])
        self.assertEqual(roles["batch"], "grp")
        self.assertIsNone(roles["id"])
        self.assertFalse(roles["confirmed_by_user"])

    def test_explicit_roles_replace_inference(self):
        m = self.build(
            [{"file": self.write_result("i.json", CLASS_IMBALANCE), "metric": "class-imbalance", "args": {"target_column": "y"}}],
            roles={"id": "stem", "confirmed_by_user": True},
        )
        self.assertIsNone(m["roles"]["target"])
        self.assertEqual(m["roles"]["id"], "stem")
        self.assertTrue(m["roles"]["confirmed_by_user"])

    def test_explicit_roles_default_to_unconfirmed(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}], roles={"id": "stem"})
        self.assertFalse(m["roles"]["confirmed_by_user"])


class TestValidate(ManifestCase):
    def test_missing_required_key_is_reported(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}])
        del m["roles"]
        self.assertTrue(manifest.validate_manifest(m))

    def test_wrong_schema_version_is_reported(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}])
        m["schema_version"] = "aidrin.assessment/v0"
        self.assertTrue(manifest.validate_manifest(m))

    @unittest.skipIf(jsonschema is None, "jsonschema not installed")
    def test_string_finding_value_is_rejected(self):
        m = self.build([{"file": self.write_result("c.json", COMPLETENESS), "metric": "completeness"}])
        m["findings"][0]["value"] = "a cell value"
        self.assertTrue(manifest.validate_manifest(m))


class TestColumnValuesParity(unittest.TestCase):
    def test_per_column_is_unchanged_by_the_refactor(self):
        raw = redaction.column_values("completeness", COMPLETENESS)
        keyed = redaction.per_column("completeness", COMPLETENESS)
        self.assertEqual(raw, {"a": 1.0, "b": 0.5})
        self.assertEqual(sorted(keyed.values()), sorted(raw.values()))
        self.assertTrue(all(k.startswith("aidrin.column.completeness.") for k in keyed))


class TestCli(ManifestCase):
    def run_cli(self, *argv):
        from aidrin.headless import cli

        out = io.StringIO()
        with patch.object(sys, "argv", ["aidrin", *argv]), contextlib.redirect_stdout(out):
            try:
                cli.main()
                code = 0
            except SystemExit as exc:
                code = exc.code or 0
        return code, out.getvalue()

    def write_plan(self):
        self.write_result("c.json", COMPLETENESS)
        plan = self.dir / "plan.json"
        plan.write_text(json.dumps(self.plan([{"file": "c.json", "metric": "completeness"}])))
        return plan

    def test_build_then_validate(self):
        plan, out = self.write_plan(), self.dir / "out" / "m.json"
        code, text = self.run_cli("manifest", "build", "--plan", str(plan), "-o", str(out))
        self.assertEqual(code, 0)
        summary = json.loads(text)
        self.assertEqual((summary["metrics"], summary["failed_metrics"]), (1, 0))
        self.assertFalse(summary["roles_confirmed"])
        code, text = self.run_cli("manifest", "validate", str(out))
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(text)["valid"])

    def test_validate_exits_nonzero_on_a_bad_manifest(self):
        bad = self.dir / "bad.json"
        bad.write_text(json.dumps({"schema_version": "aidrin.assessment/v1"}))
        code, text = self.run_cli("manifest", "validate", str(bad))
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(text)["valid"])

    def test_build_failure_exits_nonzero(self):
        plan = self.dir / "plan.json"
        plan.write_text(json.dumps(self.plan([{"file": "missing.json", "metric": "completeness"}])))
        code, _ = self.run_cli("manifest", "build", "--plan", str(plan), "-o", str(self.dir / "m.json"))
        self.assertEqual(code, 1)
        self.assertFalse((self.dir / "m.json").exists())


if __name__ == "__main__":
    unittest.main()
