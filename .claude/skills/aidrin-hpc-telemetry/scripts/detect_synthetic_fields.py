"""
Flags HPC telemetry columns that are actually deterministic functions of a
duration column (run_time/elapsed) rather than real measurements.

Motivation: on 2026-08-01, AIDRIN's `correlations` metric reported Spearman
rho = 1.00 between `avg_cpu_power_consumption` and `run_time` on Adastra's
public job-table parquet. A perfect rank correlation is a signal, not a
conclusion -- it could be a genuine (if boring) monotonic relationship, or it
could mean the column is fabricated. Direct inspection settled it: the ratio
`avg_cpu_power_consumption / run_time` was *exactly* 140.000 for every job,
zero variance -- i.e. that field was never measured, it was computed as
rate x duration somewhere upstream. This script operationalizes that direct
check (ratio mean/std, not just correlation) so it doesn't have to be
re-derived by hand on every new dataset.

A high correlation with duration is necessary but not sufficient evidence of
a synthetic field -- always follow up with this script's ratio-variance
check before concluding a column is fabricated. Conversely a real, physical
field can validly have `rho=1.0` with duration in a degenerate dataset (e.g.
if every job ran at 100% utilization) -- low ratio variance alone across a
LARGE, diverse job population is the actual tell, not the correlation.

Usage:
    python3 detect_synthetic_fields.py <flat.csv> --duration-col run_time \\
        [--candidate-cols col1,col2,...] [--rel-std-threshold 0.01]

If --candidate-cols is omitted, checks every numeric column against the
duration column.
"""
import argparse

import numpy as np
import pandas as pd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_path")
    ap.add_argument("--duration-col", required=True)
    ap.add_argument("--candidate-cols", default=None)
    ap.add_argument("--rel-std-threshold", type=float, default=0.01,
                     help="flag as likely-synthetic if ratio std/mean falls below this")
    args = ap.parse_args()

    df = pd.read_csv(args.csv_path)
    duration = pd.to_numeric(df[args.duration_col], errors="coerce")

    if args.candidate_cols:
        candidates = [c.strip() for c in args.candidate_cols.split(",")]
    else:
        candidates = [
            c for c in df.select_dtypes(include=[np.number]).columns
            if c != args.duration_col
        ]

    mask = duration > 0
    print(f"{'column':40s} {'n':>8s} {'ratio_mean':>14s} {'ratio_std':>12s} {'rel_std':>10s}  verdict")
    for col in candidates:
        vals = pd.to_numeric(df.loc[mask, col], errors="coerce")
        d = duration.loc[mask]
        valid = vals.notna() & d.notna()
        if valid.sum() < 10:
            continue
        ratio = (vals[valid] / d[valid])
        mean, std = ratio.mean(), ratio.std()
        rel_std = std / abs(mean) if mean != 0 else np.nan
        verdict = "LIKELY SYNTHETIC (fixed rate x duration)" if (
            not np.isnan(rel_std) and rel_std < args.rel_std_threshold
        ) else ""
        print(f"{col:40s} {valid.sum():8d} {mean:14.4f} {std:12.4f} {rel_std:10.4f}  {verdict}")


if __name__ == "__main__":
    main()
