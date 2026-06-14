#!/usr/bin/env python3
"""
Generate diagnostic charts for the Adastra PM counter AIDRIN analysis.
Run from the repo root after preprocess_pmcounters.py has produced the CSVs.

Usage:
    source /opt/venvs/drai/bin/activate
    python demos/adastra/plot_adastra.py
"""

import os
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
import matplotlib.ticker as mticker
from matplotlib.patches import Patch

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
SUMMARY_CSV = os.path.join(OUT_DIR, "node_summary.csv")
TIMESERIES_CSV = os.path.join(OUT_DIR, "power_timeseries.csv")

BAD_NODES = [
    "g1232", "g1320", "g1246", "g1048", "g1270",
    "g1108", "g1162", "g1180", "g1022", "g1042", "g1330",
]

STYLE = {
    "cpu":   "#4c9be8",
    "gpu":   "#e87c4c",
    "bad":   "#d62728",
    "warn":  "#ff7f0e",
    "ok":    "#2ca02c",
    "grid":  "#e0e0e0",
}


def savefig(fig, name):
    path = os.path.join(OUT_DIR, name)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    print(f"  saved → {path}")
    plt.close(fig)


# ---------------------------------------------------------------------------
# 1. Fleet power distribution (CPU vs GPU) — violin + box
# ---------------------------------------------------------------------------
def plot_power_distribution(ts: pd.DataFrame):
    fig, axes = plt.subplots(1, 2, figsize=(13, 5))
    fig.suptitle("Fleet Power Distribution by Node Type", fontsize=14, fontweight="bold")

    for ax, ntype, color, xlim in [
        (axes[0], "CPU", STYLE["cpu"], (0, 1400)),
        (axes[1], "GPU", STYLE["gpu"], (0, 4000)),
    ]:
        sub = ts[ts.node_type == ntype]["power_W"].dropna()
        # clip to physical range for the histogram (removes overflow spikes)
        clipped = sub.clip(*xlim)
        ax.hist(clipped, bins=80, color=color, alpha=0.8, edgecolor="white", linewidth=0.3)
        ax.set_title(f"{ntype} nodes  (n={len(sub):,} samples)", fontsize=12)
        ax.set_xlabel("Instantaneous power (W)")
        ax.set_ylabel("Sample count")
        ax.set_xlim(*xlim)
        ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x/1000:.0f}k" if x >= 1000 else f"{x:.0f}"))
        ax.axvline(sub.median(), color="black", lw=1.5, ls="--", label=f"median {sub.median():.0f} W")
        ax.legend(fontsize=9)
        ax.set_facecolor("#f9f9f9")
        ax.grid(axis="y", color=STYLE["grid"], zorder=0)

    fig.tight_layout()
    savefig(fig, "01_power_distribution.png")


# ---------------------------------------------------------------------------
# 2. Bad nodes — stacked bar of zero vs overflow readings
# ---------------------------------------------------------------------------
def plot_bad_nodes(df: pd.DataFrame):
    bad = df[df.node_name.isin(BAD_NODES)].copy()
    bad = bad.sort_values("bad_power_pct", ascending=True)

    fig, ax = plt.subplots(figsize=(10, 6))
    fig.suptitle("GPU Nodes with Bad Power Readings", fontsize=14, fontweight="bold")

    y = range(len(bad))
    ax.barh(y, bad["zero_power_count"], color=STYLE["warn"], label="Zero power (sensor fault)")
    ax.barh(y, bad["above_max_power_count"], left=bad["zero_power_count"],
            color=STYLE["bad"], label="Overflow / counter mismatch")

    ax.set_yticks(list(y))
    ax.set_yticklabels(bad["node_name"].tolist(), fontsize=10)
    ax.set_xlabel("Number of bad readings")
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x/1000:.0f}k"))

    # annotate bad_pct
    for i, (_, row) in enumerate(bad.iterrows()):
        total = row["zero_power_count"] + row["above_max_power_count"]
        ax.text(total + 500, i, f"{row['bad_power_pct']:.1f}%", va="center", fontsize=9)

    ax.legend(loc="lower right", fontsize=10)
    ax.set_facecolor("#f9f9f9")
    ax.grid(axis="x", color=STYLE["grid"], zorder=0)
    fig.tight_layout()
    savefig(fig, "02_bad_nodes.png")


# ---------------------------------------------------------------------------
# 3. Missing data % — sorted bar, all 900 nodes
# ---------------------------------------------------------------------------
def plot_missing_data(df: pd.DataFrame):
    df_s = df.sort_values("missing_pct", ascending=False).reset_index(drop=True)
    colors = [STYLE["bad"] if n in BAD_NODES else
              STYLE["warn"] if p > 20 else
              STYLE["gpu"] if t == "GPU" else STYLE["cpu"]
              for n, p, t in zip(df_s.node_name, df_s.missing_pct, df_s.node_type)]

    fig, ax = plt.subplots(figsize=(14, 5))
    ax.bar(range(len(df_s)), df_s["missing_pct"], color=colors, width=1.0)
    ax.axhline(df["missing_pct"].median(), color="black", ls="--", lw=1.2,
               label=f"Fleet median {df['missing_pct'].median():.1f}%")
    ax.set_title("Missing PM Counter Records per Node (all 900 nodes)", fontsize=13, fontweight="bold")
    ax.set_xlabel("Nodes (sorted by missing %)")
    ax.set_ylabel("Missing records (%)")
    ax.set_xlim(-1, len(df_s))

    legend_handles = [
        Patch(color=STYLE["bad"],  label="Bad power readings"),
        Patch(color=STYLE["warn"], label=">20% missing"),
        Patch(color=STYLE["gpu"],  label="GPU node"),
        Patch(color=STYLE["cpu"],  label="CPU node"),
        plt.Line2D([0], [0], color="black", ls="--", lw=1.2, label="Fleet median"),
    ]
    ax.legend(handles=legend_handles, fontsize=9, loc="upper right")
    ax.set_facecolor("#f9f9f9")
    ax.grid(axis="y", color=STYLE["grid"], zorder=0)
    fig.tight_layout()
    savefig(fig, "03_missing_data.png")


# ---------------------------------------------------------------------------
# 4. Gap analysis — scatter of max_gap_s vs missing_pct, sized by gap_count
# ---------------------------------------------------------------------------
def plot_gap_analysis(df: pd.DataFrame):
    fig, ax = plt.subplots(figsize=(10, 6))
    fig.suptitle("Data Gaps: Severity vs Missing Rate", fontsize=14, fontweight="bold")

    for ntype, color, marker in [("CPU", STYLE["cpu"], "o"), ("GPU", STYLE["gpu"], "s")]:
        sub = df[df.node_type == ntype]
        sc = ax.scatter(
            sub["missing_pct"],
            sub["max_gap_s"] / 3600,          # hours
            s=np.clip(sub["gap_count"] / 5, 10, 200),
            c=color, alpha=0.6, marker=marker,
            label=ntype, edgecolors="white", linewidth=0.3,
        )

    # label the worst nodes
    worst = df[df.node_name.isin(["c1399", "c1462", "g1247", "g1089", "g1000"])]
    for _, row in worst.iterrows():
        ax.annotate(row["node_name"],
                    (row["missing_pct"], row["max_gap_s"] / 3600),
                    textcoords="offset points", xytext=(6, 4), fontsize=8)

    ax.set_xlabel("Missing records (%)")
    ax.set_ylabel("Longest single gap (hours)")
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"{x:.0f}h"))
    ax.legend(fontsize=10)
    ax.set_facecolor("#f9f9f9")
    ax.grid(color=STYLE["grid"], zorder=0)
    ax.text(0.98, 0.02, "Bubble size ∝ number of gaps",
            transform=ax.transAxes, ha="right", fontsize=8, color="gray")
    fig.tight_layout()
    savefig(fig, "04_gap_analysis.png")


# ---------------------------------------------------------------------------
# 5. Power time-series for 3 bad GPU nodes vs 1 healthy GPU node
# ---------------------------------------------------------------------------
def plot_bad_node_timeseries(ts: pd.DataFrame):
    nodes_to_plot = ["g1232", "g1320", "g1048", "g1001"]   # 3 bad + 1 healthy
    titles = {
        "g1232": "g1232 — zero + overflow (99.9% bad)",
        "g1320": "g1320 — zero power only (61.5% bad)",
        "g1048": "g1048 — counter overflow (31.4% bad)",
        "g1001": "g1001 — healthy GPU node (reference)",
    }
    colors = {
        "g1232": STYLE["bad"],
        "g1320": STYLE["warn"],
        "g1048": "#9467bd",
        "g1001": STYLE["ok"],
    }

    fig, axes = plt.subplots(4, 1, figsize=(13, 11), sharex=False)
    fig.suptitle("Power Time-Series: Bad GPU Nodes vs Healthy Reference", fontsize=13, fontweight="bold")

    t0_global = ts["timestamp_s"].min()

    for ax, node in zip(axes, nodes_to_plot):
        sub = ts[ts.node_name == node].sort_values("timestamp_s")
        x = (sub["timestamp_s"] - t0_global) / 86400  # days from start
        y = sub["power_W"].clip(0, 6000)               # clip for axis legibility

        ax.plot(x, y, color=colors[node], lw=0.8, alpha=0.85)
        ax.set_title(titles[node], fontsize=10, loc="left")
        ax.set_ylabel("Power (W)")
        ax.set_facecolor("#f9f9f9")
        ax.grid(color=STYLE["grid"], zorder=0)

        # mark zeros
        zeros = sub[sub["power_W"] == 0]
        if len(zeros):
            zx = (zeros["timestamp_s"] - t0_global) / 86400
            ax.scatter(zx, [0] * len(zx), color="red", s=4, zorder=5, label=f"{len(zeros)} zero readings")
            ax.legend(fontsize=8, loc="upper right")

    axes[-1].set_xlabel("Days since 2026-01-31")
    fig.tight_layout()
    savefig(fig, "05_bad_node_timeseries.png")


# ---------------------------------------------------------------------------
# 6. Summary dashboard
# ---------------------------------------------------------------------------
def plot_dashboard(df: pd.DataFrame):
    cpu = df[df.node_type == "CPU"]
    gpu = df[df.node_type == "GPU"]

    # Categories for pie
    severe_bad   = df[df.bad_power_pct > 30]
    moderate_bad = df[(df.bad_power_pct > 0) & (df.bad_power_pct <= 30)]
    high_missing = df[(df.bad_power_pct == 0) & (df.missing_pct > 20)]
    clean        = df[(df.bad_power_pct == 0) & (df.missing_pct <= 20)]

    fig = plt.figure(figsize=(14, 8))
    fig.suptitle("Adastra PM Counter — Fleet Data Quality Dashboard", fontsize=14, fontweight="bold")
    gs = gridspec.GridSpec(2, 3, figure=fig, hspace=0.4, wspace=0.4)

    # --- Pie: node health categories ---
    ax_pie = fig.add_subplot(gs[0, 0])
    sizes  = [len(clean), len(high_missing), len(moderate_bad), len(severe_bad)]
    labels = ["Clean", ">20% missing", "Moderate bad power", "Severe bad power"]
    clrs   = [STYLE["ok"], STYLE["warn"], STYLE["gpu"], STYLE["bad"]]
    wedges, texts, autotexts = ax_pie.pie(
        sizes, labels=labels, colors=clrs, autopct="%1.0f%%",
        startangle=90, pctdistance=0.75,
        wedgeprops=dict(edgecolor="white", linewidth=1.5),
    )
    for at in autotexts:
        at.set_fontsize(9)
    ax_pie.set_title("Node Health (900 total)", fontsize=10)

    # --- Bar: mean power by node type ---
    ax_pwr = fig.add_subplot(gs[0, 1])
    cpu_mean = cpu["power_mean_W"].median()
    gpu_clean_mean = gpu[~gpu.node_name.isin(BAD_NODES)]["power_mean_W"].median()
    bars = ax_pwr.bar(["CPU\n(median)", "GPU clean\n(median)"],
                      [cpu_mean, gpu_clean_mean],
                      color=[STYLE["cpu"], STYLE["gpu"]], width=0.5)
    ax_pwr.bar_label(bars, fmt="%.0f W", padding=3, fontsize=9)
    ax_pwr.set_ylabel("Node power (W)")
    ax_pwr.set_title("Typical Node Power", fontsize=10)
    ax_pwr.set_facecolor("#f9f9f9")
    ax_pwr.set_ylim(0, max(cpu_mean, gpu_clean_mean) * 1.25)

    # --- Histogram: missing_pct distribution ---
    ax_miss = fig.add_subplot(gs[0, 2])
    ax_miss.hist(df["missing_pct"], bins=40, color=STYLE["cpu"], edgecolor="white", linewidth=0.3)
    ax_miss.axvline(df["missing_pct"].median(), color="black", ls="--", lw=1.2,
                    label=f"median {df['missing_pct'].median():.1f}%")
    ax_miss.set_title("Missing Records Distribution", fontsize=10)
    ax_miss.set_xlabel("Missing %")
    ax_miss.set_ylabel("Node count")
    ax_miss.legend(fontsize=8)
    ax_miss.set_facecolor("#f9f9f9")

    # --- Horizontal bar: top 8 worst bad_power_pct ---
    ax_worst = fig.add_subplot(gs[1, :2])
    worst = df[df.bad_power_pct > 0].nlargest(8, "bad_power_pct")
    colors_w = [STYLE["bad"] if p > 30 else STYLE["warn"] for p in worst["bad_power_pct"]]
    bars2 = ax_worst.barh(worst["node_name"], worst["bad_power_pct"], color=colors_w)
    ax_worst.bar_label(bars2, fmt="%.1f%%", padding=3, fontsize=9)
    ax_worst.set_xlabel("Bad power readings (%)")
    ax_worst.set_title("Nodes with Highest Bad-Power Rate", fontsize=10)
    ax_worst.set_facecolor("#f9f9f9")
    ax_worst.grid(axis="x", color=STYLE["grid"], zorder=0)
    ax_worst.set_xlim(0, 115)

    # --- Stats text box ---
    ax_txt = fig.add_subplot(gs[1, 2])
    ax_txt.axis("off")
    stats = (
        f"Dataset: Jan 31 – May 26 2026\n"
        f"Nodes: 900  (544 CPU, 356 GPU)\n"
        f"Total records: ~144 million\n"
        f"Sample interval: ~55 s\n\n"
        f"CPU data quality:  CLEAN\n"
        f"  • 0 bad power readings\n"
        f"  • Power range: 283–1127 W\n\n"
        f"GPU data quality:  14 problem nodes\n"
        f"  • 471,713 bad readings (0.8%)\n"
        f"  • Zero-power faults: 7 nodes\n"
        f"  • Counter overflow: 8 nodes\n\n"
        f"Fleet missing (baseline): ~12%\n"
        f"Nodes with >20% missing: 7"
    )
    ax_txt.text(0.05, 0.95, stats, transform=ax_txt.transAxes,
                va="top", fontsize=9, fontfamily="monospace",
                bbox=dict(boxstyle="round,pad=0.5", facecolor="#f0f4ff", edgecolor="#aab0cc"))

    savefig(fig, "00_dashboard.png")


# ---------------------------------------------------------------------------
def main():
    print("Loading data...")
    df = pd.read_csv(SUMMARY_CSV)
    ts = pd.read_csv(TIMESERIES_CSV)
    print(f"  node_summary: {len(df)} rows")
    print(f"  power_timeseries: {len(ts):,} rows")
    print()

    print("Generating plots...")
    plot_dashboard(df)
    plot_power_distribution(ts)
    plot_bad_nodes(df)
    plot_missing_data(df)
    plot_gap_analysis(df)
    plot_bad_node_timeseries(ts)

    print(f"\nAll plots written to {OUT_DIR}/")


if __name__ == "__main__":
    main()
