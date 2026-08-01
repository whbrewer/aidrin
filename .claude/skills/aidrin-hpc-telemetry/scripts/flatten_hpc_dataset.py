"""
Flattens an HPC job/telemetry table (parquet or CSV) into a plain CSV that
the `aidrin` CLI can read directly.

HPC job-table exports frequently store per-node or per-timestep readings as
an array inside a single cell (e.g. one row per job, with a
`node_power_consumption` column holding an array of length `num_nodes_alloc`).
AIDRIN's CLI expects flat scalar columns, so array-valued columns must be
collapsed first. This script does that generically -- it does not assume
any particular schema -- and optionally derives a wait/queue-time column
from a submit/start timestamp pair, which is almost always worth having for
HPC job tables and is never present as a raw column.

IMPORTANT: before trusting any flattening strategy, check whether the array
actually varies within a row. A prior finding (Adastra's public job-table
parquet, 2026-08-01) discovered every element of a given job's per-node power
arrays was an *identical repeated value*, not real per-node telemetry -- in
that case mean/first/sum all recover the same number, so it doesn't matter
which you pick, but if the array had real per-node variation, `mean` would
silently discard it. Use --report-array-variance to check this before
picking a strategy on a new dataset.

Usage:
    python3 flatten_hpc_dataset.py <input.parquet|input.csv> --out flat.csv \\
        [--array-strategy mean|first|sum|max] \\
        [--submit-col submit_time --start-col start_time --wait-col wait_time_sec] \\
        [--drop col1,col2,...] \\
        [--report-array-variance]
"""
import argparse
import sys

import numpy as np
import pandas as pd


def load(path):
    if path.endswith(".parquet"):
        return pd.read_parquet(path)
    return pd.read_csv(path)


def is_array_col(series):
    sample = series.dropna()
    if sample.empty:
        return False
    return sample.apply(lambda v: hasattr(v, "__len__") and not isinstance(v, str)).all()


def flatten(series, strategy):
    fn = {"mean": np.mean, "first": lambda a: a[0], "sum": np.sum, "max": np.max}[strategy]
    return series.apply(lambda a: float(fn(a)) if hasattr(a, "__len__") and len(a) else np.nan)


def report_array_variance(df, array_cols):
    print("=== array-column variance report ===", file=sys.stderr)
    for col in array_cols:
        sample = df[col].dropna()
        if sample.empty:
            continue
        within_row_std = sample.apply(lambda a: float(np.std(a)) if len(a) > 1 else 0.0)
        n_multi = (sample.apply(len) > 1).sum()
        print(
            f"{col}: {n_multi} rows have array length > 1; "
            f"median within-row std = {within_row_std.median():.6g} "
            f"(near 0 => elements are repeated/identical, not real per-element variation)",
            file=sys.stderr,
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input_path")
    ap.add_argument("--out", default="flat.csv")
    ap.add_argument("--array-strategy", choices=["mean", "first", "sum", "max"], default="mean")
    ap.add_argument("--submit-col", default=None)
    ap.add_argument("--start-col", default=None)
    ap.add_argument("--wait-col", default="wait_time_sec")
    ap.add_argument("--drop", default="", help="comma-separated column names to drop after flattening")
    ap.add_argument("--report-array-variance", action="store_true")
    args = ap.parse_args()

    df = load(args.input_path)

    array_cols = [c for c in df.columns if is_array_col(df[c])]
    if array_cols:
        print(f"flattening array-valued columns ({args.array_strategy}): {array_cols}", file=sys.stderr)
        if args.report_array_variance:
            report_array_variance(df, array_cols)
        for col in array_cols:
            df[f"{col}"] = flatten(df[col], args.array_strategy)

    if args.submit_col and args.start_col:
        df[args.wait_col] = (
            pd.to_datetime(df[args.start_col]) - pd.to_datetime(df[args.submit_col])
        ).dt.total_seconds()

    drop_cols = [c.strip() for c in args.drop.split(",") if c.strip()]
    df = df.drop(columns=[c for c in drop_cols if c in df.columns])

    for col in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[col]):
            df[col] = df[col].astype(str)

    df.to_csv(args.out, index=False)
    print(f"wrote {args.out}: {df.shape[0]} rows x {df.shape[1]} cols", file=sys.stderr)


if __name__ == "__main__":
    main()
