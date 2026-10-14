"""Machine-readable record of one AIDRIN assessment (``aidrin_assessment.json``).

The manifest says what was assessed, which column roles were used, which metrics
ran with which arguments, and what came back. It carries no readiness verdict:
``direction`` on a finding says which way is better, never whether a value passes.

Design: ``docs/superpowers/specs/2026-10-14-assessment-manifest-design.md``.

Phase 1 builds a manifest from metric JSON that already exists
(:func:`build_manifest`). Raw metric JSON records neither the metric name, its
arguments, nor the table it ran on, so the caller supplies a *plan* that does.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from aidrin._version import __version__
from aidrin.telemetry import redaction

SCHEMA_VERSION = "aidrin.assessment/v1"

# Which way is better for each projected key, restating the "Direction" notes in
# .claude/skills/aidrin/reference/metrics.md. This says nothing about thresholds.
# "informational" means the metric describes the data without a better direction.
HIGHER, LOWER, INFO = "higher_is_better", "lower_is_better", "informational"

DIRECTION = {
    # quality
    "aidrin.quality.completeness": HIGHER,
    "aidrin.quality.duplicity": LOWER,
    "aidrin.quality.outliers": LOWER,
    "aidrin.quality.duplicate_rows": LOWER,
    "aidrin.quality.duplicity_by_features": LOWER,
    "aidrin.quality.feature_coverage_ratio": HIGHER,
    "aidrin.quality.covered_features": HIGHER,
    "aidrin.quality.temporal_completeness": HIGHER,
    "aidrin.quality.present_intervals": HIGHER,
    "aidrin.quality.row_level_completeness": HIGHER,
    "aidrin.quality.complete_rows": HIGHER,
    "aidrin.quality.max_batch_null_count": LOWER,
    "aidrin.quality.invalid_file_references": LOWER,
    "aidrin.quality.valid_file_references": HIGHER,
    "aidrin.quality.custom_outliers": LOWER,
    "aidrin.quality.max_custom_outlier_rate": LOWER,
    # structure
    "aidrin.structure.constant_feature_count": LOWER,
    "aidrin.structure.total_features": INFO,
    "aidrin.structure.max_pairwise_correlation": LOWER,
    "aidrin.structure.max_abs_skewness": LOWER,
    "aidrin.structure.max_abs_kurtosis": LOWER,
    # impact on AI
    "aidrin.impact.max_correlation": INFO,
    "aidrin.impact.max_target_correlation": INFO,
    # fairness
    "aidrin.fairness.class_imbalance": LOWER,
    "aidrin.fairness.max_representation_imbalance": INFO,
    "aidrin.fairness.max_statistical_disparity": LOWER,
    # governance
    "aidrin.governance.k_anonymity": HIGHER,
    "aidrin.governance.l_diversity": HIGHER,
    "aidrin.governance.t_closeness": LOWER,
    "aidrin.governance.entropy_risk": HIGHER,
    "aidrin.governance.multiple_attribute_risk": LOWER,
    "aidrin.governance.max_single_attribute_risk": LOWER,
    "aidrin.governance.hipaa_flagged_columns": LOWER,
    "aidrin.governance.hipaa_total_flags": LOWER,
    "aidrin.governance.max_dp_mean_shift": INFO,
    "aidrin.governance.max_dp_variance_shift": INFO,
}

# Per-column findings are named aidrin.column.<metric>; the column goes in `column`.
# Only metrics whose per-column mapping is keyed by a real column name belong here.
# correlations is keyed by column *pairs* and representation_rate by pairs of
# attribute *values* (cell values), so neither yields a per-column finding; their
# dataset-level numbers still appear as findings.
COLUMN_DIRECTION = {
    "completeness": HIGHER,
    "outliers": LOWER,
    "skewness": LOWER,
    "kurtosis": LOWER,
    "feature_relevance": INFO,
}

# Metric argument -> role it implies. Used only when the plan declares no roles,
# and the result is always marked unconfirmed: an argument someone passed once is
# not the same as a role the user confirmed.
_ROLE_ARGS = {
    "target_column": ("target", False),
    "id_column": ("id", False),
    "batch_column": ("batch", False),
    "sensitive_column": ("sensitive", True),
    "sensitive_attribute_column": ("sensitive", True),
    "quasi_identifiers": ("quasi_identifiers", True),
}


class ManifestError(ValueError):
    """The plan or its inputs cannot produce a trustworthy manifest."""


def metric_key(name):
    """``class-imbalance`` and ``class_imbalance`` both name the same metric."""
    return str(name).strip().lower().replace("-", "_")


def load_schema():
    path = Path(__file__).parent / "schemas" / "assessment_v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def validate_manifest(manifest):
    """Return a list of problems; empty means the manifest is valid.

    Uses ``jsonschema`` when it is installed. Without it, only the required
    top-level keys and the schema version are checked, which is weaker; the
    return value does not say which check ran, so install ``jsonschema`` in CI.
    """
    schema = load_schema()
    try:
        import jsonschema
    except ImportError:
        problems = [f"missing required key: {k}" for k in schema["required"] if k not in manifest]
        if manifest.get("schema_version") != SCHEMA_VERSION:
            problems.append(f"schema_version is not {SCHEMA_VERSION}")
        return problems

    validator = jsonschema.Draft202012Validator(schema)
    return [
        f"{'/'.join(str(p) for p in err.absolute_path) or '<root>'}: {err.message}"
        for err in sorted(validator.iter_errors(manifest), key=lambda e: list(e.absolute_path))
    ]


def build_findings(key, result):
    """Numbers-only findings for one metric result, via the MLflow projection."""
    findings = []
    for name, value in redaction.project(key, result).items():
        findings.append(
            {
                "metric": key.replace("_", "-"),
                "scope": "dataset",
                "name": name,
                "value": value,
                "direction": DIRECTION.get(name, INFO),
            }
        )
    column_values = redaction.column_values(key, result) if key in COLUMN_DIRECTION else {}
    for column, value in column_values.items():
        findings.append(
            {
                "metric": key.replace("_", "-"),
                "scope": "column",
                "name": f"aidrin.column.{key}",
                "column": column,
                "value": value,
                "direction": COLUMN_DIRECTION[key],
            }
        )
    return findings


def _split(value):
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [part.strip() for part in str(value).split(",") if part.strip()]


def infer_roles(metrics):
    """Roles implied by the arguments the metrics were run with. Never confirmed."""
    roles = {
        "target": None,
        "sensitive": [],
        "quasi_identifiers": [],
        "id": None,
        "batch": None,
        "confirmed_by_user": False,
        "notes": "Inferred from metric arguments; not confirmed by the user.",
    }
    for entry in metrics:
        for arg, value in (entry.get("args") or {}).items():
            if arg not in _ROLE_ARGS or not value:
                continue
            role, is_list = _ROLE_ARGS[arg]
            if is_list:
                for col in _split(value):
                    if col not in roles[role]:
                        roles[role].append(col)
            elif roles[role] is None:
                roles[role] = str(value)
    return roles


def _explicit_roles(raw):
    roles = {
        "target": raw.get("target"),
        "sensitive": _split(raw.get("sensitive") or []),
        "quasi_identifiers": _split(raw.get("quasi_identifiers") or []),
        "id": raw.get("id"),
        "batch": raw.get("batch"),
        "confirmed_by_user": bool(raw.get("confirmed_by_user", False)),
        "notes": raw.get("notes"),
    }
    return roles


def describe_dataset(spec, base_dir):
    """Dataset facts, from the plan where given, else read with AIDRIN's own parser."""
    path = Path(spec["path"])
    if not path.is_absolute():
        path = (base_dir / path).resolve()

    ext = path.suffix.lower()
    rows, columns, schema = spec.get("rows"), spec.get("columns"), spec.get("schema")
    if rows is None or columns is None or schema is None:
        if not path.exists():
            raise ManifestError(
                f"dataset not found: {path}. Provide rows, columns and schema in the plan "
                "if the table is not available here."
            )
        from aidrin.file_handling.file_parser import read_file

        df = read_file((str(path), path.name, ext))
        rows = int(len(df)) if rows is None else rows
        columns = int(df.shape[1]) if columns is None else columns
        schema = (
            [{"name": str(c), "dtype": str(t)} for c, t in df.dtypes.items()]
            if schema is None
            else schema
        )

    out = {
        "path": str(path),
        "format": spec.get("format") or ext.lstrip("."),
        "rows": rows,
        "columns": columns,
        "schema": schema,
    }
    if spec.get("source_path"):
        out["source_path"] = str(spec["source_path"])
    if spec.get("sha256"):
        out["sha256"] = spec["sha256"]
    return out


def _category(key):
    from aidrin.headless.api import METRIC_REGISTRY

    meta = METRIC_REGISTRY.get(key)
    return meta["category"] if meta else None


def _read_result(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError(f"result file not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise ManifestError(f"result file is not valid JSON: {path} ({exc})") from None


def _metric_entry(item, base_dir, include_raw):
    if "file" not in item or "metric" not in item:
        raise ManifestError(f"each result needs 'file' and 'metric': {item!r}")
    path = Path(item["file"])
    if not path.is_absolute():
        path = base_dir / path
    result = _read_result(path)
    key = metric_key(item["metric"])

    failed = isinstance(result, dict) and "Error" in result
    entry = {
        "metric": key.replace("_", "-"),
        "args": item.get("args") or {},
        "status": "error" if failed else "ok",
        "result": None,
        "error": None,
    }
    category = item.get("category") or _category(key)
    if category:
        entry["category"] = category
    if "duration_s" in item:
        entry["duration_s"] = item["duration_s"]

    if failed:
        message = str(result.get("Error")) if include_raw else "<redacted>"
        entry["error"] = {"type": str(result.get("ErrorType") or "Error"), "message": message}
    else:
        entry["result"] = result if include_raw else redaction.redact_result(key, result)
    return key, entry, result


def build_manifest(plan, base_dir=".", include_raw=False, now=None):
    """Build a manifest dict from a plan (see the spec, "Producing a manifest")."""
    base_dir = Path(base_dir).resolve()
    if "dataset" not in plan or "path" not in plan["dataset"]:
        raise ManifestError("plan needs dataset.path")
    if not plan.get("results"):
        raise ManifestError("plan needs at least one entry under results")

    metrics, findings = [], []
    for item in plan["results"]:
        key, entry, result = _metric_entry(item, base_dir, include_raw)
        metrics.append(entry)
        if entry["status"] == "ok":
            findings.extend(build_findings(key, result))

    roles = _explicit_roles(plan["roles"]) if "roles" in plan else infer_roles(metrics)

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "tool": {"name": "aidrin", "version": __version__},
        "created_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": describe_dataset(plan["dataset"], base_dir),
        "intended_use": plan.get("intended_use"),
        "redaction": "raw" if include_raw else "redacted",
        "roles": roles,
        "metrics": metrics,
        "findings": findings,
    }
    if plan.get("artifacts"):
        artifacts = dict(plan["artifacts"])
        for k in ("report_md", "raw_dir"):
            if artifacts.get(k) and not Path(artifacts[k]).is_absolute():
                artifacts[k] = str((base_dir / artifacts[k]).resolve())
        manifest["artifacts"] = artifacts

    problems = validate_manifest(manifest)
    if problems:
        raise ManifestError("built manifest is invalid:\n  " + "\n  ".join(problems))
    return manifest


def load_plan(path):
    """Read a plan from JSON or YAML; returns ``(plan, base_dir)``."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        import yaml

        plan = yaml.safe_load(text)
    else:
        plan = json.loads(text)
    if not isinstance(plan, dict):
        raise ManifestError(f"plan must be a mapping: {path}")
    return plan, path.parent


def write_manifest(manifest, out_path):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return out_path
