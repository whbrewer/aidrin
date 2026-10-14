# Assessment manifest: a machine-readable record of one AIDRIN assessment

Date: 2026-10-14
Status: Draft for review (schema only, no implementation)

## Summary

An AIDRIN assessment today produces per-metric JSON and a markdown report. The facts that
downstream tools most need, the confirmed column roles and which metrics ran with which
arguments, exist only as prose in the report. REDI (transforms data) and SetGo (metadata,
FAIR, publication) cannot consume them without parsing markdown.

This spec defines `aidrin_assessment.json`: one tool-neutral file per assessment, written next
to the report. It records what was assessed, the roles the user confirmed, what ran, and what
came back. It does **not** record a ready/not-ready verdict. AIDRIN reports evidence and the
user decides.

## Goals

- REDI can choose preprocessing and split behavior from the manifest (stratify column,
  outlier handling) without re-asking for column roles.
- SetGo can attach the assessment to a dataset's `metadata.json` by reference.
- A later run can re-execute the same metrics with the same roles on a different file
  (the planned `aidrin compare`).
- The manifest is valid with partial information: roles unconfirmed, some metrics failed.

## Non-goals

| Not included | Reason |
|---|---|
| A readiness score or verdict | Judgment belongs to the user; the existing skill already forbids it |
| Replacing the markdown report | The report is for people, the manifest for tools |
| REDI- or SetGo-specific fields | Keeps the file usable by either, and by anything else |
| Remedy outputs | Remedied files are linked under `artifacts`; remedy logic stays in custom metrics |

## File

Name: `aidrin_assessment.json`. Location: next to the markdown report. Encoding: UTF-8 JSON.
`schema_version` is `"aidrin.assessment/v1"`. Consumers must ignore unknown fields, and
producers may add fields without a version bump. Removing or retyping a field bumps the
version.

## Fields

| Field | Required | Notes |
|---|---|---|
| `schema_version` | yes | `"aidrin.assessment/v1"` |
| `tool` | yes | `{name: "aidrin", version}`; version from `aidrin/_version.py` |
| `created_at` | yes | ISO 8601 UTC |
| `session_id` | no | The MLflow session id, when tracking is enabled, to link the two records |
| `dataset.path` | yes | Absolute path of the file AIDRIN actually parsed |
| `dataset.source_path` | no | The original data if `path` is a flattened or converted copy |
| `dataset.format` | yes | `csv`, `parquet`, `npz`, `h5`, ... |
| `dataset.rows`, `dataset.columns` | yes | Counts, from AIDRIN's own parser |
| `dataset.sha256` | no | Lets a consumer detect that the file changed after assessment |
| `dataset.schema` | yes | `[{name, dtype}]`, in column order |
| `intended_use` | no | The user's words, e.g. "train and publish" |
| `roles` | yes | See below; may be present with every field empty |
| `metrics[]` | yes | One entry per metric attempted |
| `findings[]` | no | Normalized view of `metrics[].result`; see below |
| `artifacts` | no | `{report_md, raw_dir, remedied_files[]}` |

### `roles`

```json
{
  "target": "income",
  "sensitive": ["sex", "race"],
  "quasi_identifiers": ["zip", "age"],
  "id": null,
  "confirmed_by_user": true,
  "notes": "zip treated as a quasi-identifier at the user's direction"
}
```

`confirmed_by_user` is the field that matters. Privacy and fairness results are only as good
as these roles, so a consumer must be able to tell confirmed roles from inferred ones. When
false, consumers should treat the roles as suggestions and ask.

### `metrics[]`

```json
{
  "metric": "class-imbalance",
  "category": "fairness-and-bias",
  "args": {"target_column": "income"},
  "status": "ok",
  "result": {"...": "raw AIDRIN output, unmodified"},
  "error": null,
  "duration_s": 0.4
}
```

`metric` uses the dash form from `aidrin list`. `args` uses named keys, not positional order.
`status` is `ok` or `error`. A failed metric records `error: {type, message}` and a null
`result`. AIDRIN's CLI exits 0 on metric failure, so this field is how consumers detect it.

### `findings[]`

Metric outputs have unrelated shapes (`Overall Completeness`, `Outlier scores`,
`Duplicate percentage`). `findings` is a flat, fixed-vocabulary view so consumers do not need
per-metric parsing code:

```json
{
  "metric": "outliers",
  "scope": "column",
  "column": "hours_per_week",
  "name": "outlier_proportion",
  "value": 0.087,
  "direction": "lower_is_better"
}
```

| Field | Values |
|---|---|
| `scope` | `dataset` or `column` |
| `column` | present when `scope` is `column` |
| `name` | stable snake_case id, defined per metric in `reference/metrics.md` |
| `direction` | `higher_is_better`, `lower_is_better`, or `informational` |

`direction` restates what `reference/metrics.md` already documents. It describes which way is
better, not whether a value passes. No thresholds appear anywhere in the manifest.

`findings` is derived from `metrics[].result`, never the other way round. If a metric has no
mapping yet, it appears in `metrics` only.

## JSON Schema (draft 2020-12)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://aidrin.dev/schema/assessment/v1",
  "title": "AIDRIN assessment manifest (v1)",
  "type": "object",
  "required": ["schema_version", "tool", "created_at", "dataset", "roles", "metrics"],
  "additionalProperties": true,
  "properties": {
    "schema_version": {"const": "aidrin.assessment/v1"},
    "tool": {
      "type": "object",
      "required": ["name", "version"],
      "properties": {"name": {"const": "aidrin"}, "version": {"type": "string"}}
    },
    "created_at": {"type": "string", "format": "date-time"},
    "session_id": {"type": ["string", "null"]},
    "dataset": {
      "type": "object",
      "required": ["path", "format", "rows", "columns", "schema"],
      "properties": {
        "path": {"type": "string"},
        "source_path": {"type": ["string", "null"]},
        "format": {"type": "string"},
        "rows": {"type": "integer", "minimum": 0},
        "columns": {"type": "integer", "minimum": 0},
        "sha256": {"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"},
        "schema": {
          "type": "array",
          "items": {
            "type": "object",
            "required": ["name", "dtype"],
            "properties": {"name": {"type": "string"}, "dtype": {"type": "string"}}
          }
        }
      }
    },
    "intended_use": {"type": ["string", "null"]},
    "roles": {
      "type": "object",
      "required": ["confirmed_by_user"],
      "properties": {
        "target": {"type": ["string", "null"]},
        "sensitive": {"type": "array", "items": {"type": "string"}},
        "quasi_identifiers": {"type": "array", "items": {"type": "string"}},
        "id": {"type": ["string", "null"]},
        "confirmed_by_user": {"type": "boolean"},
        "notes": {"type": ["string", "null"]}
      }
    },
    "metrics": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["metric", "status"],
        "properties": {
          "metric": {"type": "string"},
          "category": {"type": "string"},
          "args": {"type": "object"},
          "status": {"enum": ["ok", "error"]},
          "result": {"type": ["object", "null"]},
          "error": {
            "type": ["object", "null"],
            "properties": {"type": {"type": "string"}, "message": {"type": "string"}}
          },
          "duration_s": {"type": "number", "minimum": 0}
        }
      }
    },
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["metric", "scope", "name", "value", "direction"],
        "properties": {
          "metric": {"type": "string"},
          "scope": {"enum": ["dataset", "column"]},
          "column": {"type": "string"},
          "name": {"type": "string"},
          "value": {"type": ["number", "integer", "string", "boolean"]},
          "direction": {"enum": ["higher_is_better", "lower_is_better", "informational"]}
        }
      }
    },
    "artifacts": {
      "type": "object",
      "properties": {
        "report_md": {"type": ["string", "null"]},
        "raw_dir": {"type": ["string", "null"]},
        "remedied_files": {"type": "array", "items": {"type": "string"}}
      }
    }
  }
}
```

## Example

```json
{
  "schema_version": "aidrin.assessment/v1",
  "tool": {"name": "aidrin", "version": "2026.08.2"},
  "created_at": "2026-10-14T16:20:00Z",
  "dataset": {
    "path": "/data/adult.csv",
    "format": "csv",
    "rows": 32561,
    "columns": 15,
    "schema": [{"name": "age", "dtype": "int64"}, {"name": "income", "dtype": "object"}]
  },
  "intended_use": "train a classifier and publish",
  "roles": {
    "target": "income",
    "sensitive": ["sex"],
    "quasi_identifiers": ["age", "zip"],
    "id": null,
    "confirmed_by_user": true
  },
  "metrics": [
    {"metric": "completeness", "category": "data-quality", "args": {}, "status": "ok",
     "result": {"Overall Completeness": 0.998}},
    {"metric": "class-imbalance", "category": "fairness-and-bias",
     "args": {"target_column": "income"}, "status": "ok", "result": {}}
  ],
  "findings": [
    {"metric": "completeness", "scope": "dataset", "name": "overall_completeness",
     "value": 0.998, "direction": "higher_is_better"}
  ],
  "artifacts": {"report_md": "/data/adult_report.md"}
}
```

## Open questions

1. **Raw results can contain data values.** `duplicity-by-features` returns `Feature values`
   for the largest duplicate groups, and other metrics may echo category values. A manifest
   that travels to SetGo or a catalog could leak rows from a sensitive dataset. Options:
   redact `result` using the existing `aidrin/telemetry/redaction.py`, or make `result`
   opt-in with `findings` as the default shareable view. This should be decided before
   implementation. Recommendation: redact by default.
2. **Who writes it.** Candidates: `end_assessment` (MCP) plus an `aidrin assess-manifest`
   CLI command, or the metric runner itself accumulating state per session. The MLflow
   session already tracks the same set of metric calls, so reusing that hook is the likely
   answer, but it only runs when tracking is enabled. A manifest should not depend on MLflow.
3. **Findings vocabulary.** The `name` values need a per-metric table. Start with the
   zero-arg quality metrics and class-imbalance, then extend, so REDI's first consumer has
   something real to key on.
4. **`sha256` cost.** Hashing a multi-GB file is slow. Make it opt-in, or skip it above a size
   threshold.
5. **Roles storage.** Should roles also live in a standalone `aidrin roles` file so they
   survive across assessments, or only inside each manifest? Per-manifest is simpler and is
   what this draft assumes.

## Consumers (for context, not part of this spec)

- **REDI:** `redi run --aidrin-report <manifest>` reads `roles` and `findings` and records the
  manifest path in `metadata.json`.
- **SetGo:** reads the manifest path from `metadata.json` and can surface the assessment in
  a data card.
