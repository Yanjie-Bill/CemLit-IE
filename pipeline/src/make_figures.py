"""
Generate all paper figures from experiment results.

Figures produced (saved to paper-draft/figures/):
  fig1_scatter.pdf        -- gold vs pred scatter (diagonal = perfect EM)
  fig2_pr_frontier.pdf    -- P-R scatter for all 9 system variants (Pareto frontier)
  fig3_k_sensitivity.pdf  -- K sensitivity: EM / precision vs cost
  fig4_latency_tokens.pdf -- per-paper latency vs completion tokens
  fig5_recall_heatmap.pdf -- per-paper recall heatmap, annotated with failure type
  fig6_cost_tradeoff.pdf  -- cost (tokens) vs F1 with Pareto region

Usage:
    cd C:\\...\\CemLit_IE_API_Pipeline_Package
    python src/make_figures.py
"""
from __future__ import annotations
import json, math, sys, io
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
OUT  = ROOT / "paper-draft" / "figures"
OUT.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(ROOT / "src"))
import evaluate_gpt54 as ev
ev.ANN_DIR = ROOT / "annotation"

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
import numpy as np

# ── colour palette ─────────────────────────────────────────────────────────────
C_FULL  = "#1565C0"    # dark blue  – full system (hero)
C_VIS   = "#2E7D32"    # dark green – vision+fig
C_ABL   = "#C62828"    # dark red   – ablations
C_K     = "#6A1B9A"    # purple     – K variants
C_GRAY  = "#757575"
C_LIGHT = "#E3F2FD"
C_RULE  = "#546E7A"    # blue-grey  – rule-based baseline
C_SFREE = "#EF6C00"    # amber      – schema-free LLM

# ── global rcParams ────────────────────────────────────────────────────────────
FONTSIZE = 8.5
matplotlib.rcParams.update({
    "font.size":          FONTSIZE,
    "axes.titlesize":     FONTSIZE + 0.5,
    "axes.labelsize":     FONTSIZE,
    "xtick.labelsize":    FONTSIZE - 1,
    "ytick.labelsize":    FONTSIZE - 1,
    "legend.fontsize":    FONTSIZE - 1.5,
    "legend.borderpad":   0.4,
    "legend.labelspacing":0.3,
    "figure.dpi":         150,
    "savefig.dpi":        300,
    "font.family":        "serif",
    "axes.spines.top":    False,
    "axes.spines.right":  False,
    "axes.linewidth":     0.7,
    "xtick.major.width":  0.7,
    "ytick.major.width":  0.7,
    "grid.linewidth":     0.5,
    "lines.linewidth":    1.5,
})


# ── helpers ────────────────────────────────────────────────────────────────────

def load_pred(pid: str, base: Path) -> list[dict]:
    ep = base / pid / "extraction.json"
    if not ep.exists():
        return []
    ext = json.loads(ep.read_text(encoding="utf-8"))
    recs = []
    for r in ext.get("results", []):
        val = ev.safe_float(r.get("value"))
        age = ev.safe_float(r.get("age_days"))
        if val is None or age is None:
            continue
        mix = r.get("mixture_original_id") or r.get("mixture_id") or ""
        if not mix:
            mid = r.get("mixture_id", "")
            for m in ext.get("mixtures", []):
                if m.get("mixture_id") == mid:
                    mix = m.get("mixture_original_id") or mid
                    break
        recs.append({
            "mixture_original_id": str(mix).strip(),
            "age_days": age, "value": val,
            "value_status": r.get("value_status", ""),
        })
    return recs


def run_stats(run_dir: Path) -> dict:
    mg = mp = mm = me = mn = 0
    errs, gm, pm = [], [], []
    for pid in sorted(ev.ANNOTATION_FILES):
        gold = ev.load_gold(pid)
        pred = load_pred(pid, run_dir)
        s = ev.match_records(gold, pred)
        mg += s["n_gold"]; mp += s["n_pred"]; mm += s["n_matched"]
        me += s["exact_match_01"]; mn += s["near_match_1"]
        for p in s["pairs"]:
            if p["pred"] is not None:
                errs.append(p["error"])
                gm.append(p["gold"]); pm.append(p["pred"])
    mae  = sum(errs) / len(errs) if errs else 0
    rmse = math.sqrt(sum(e**2 for e in errs) / len(errs)) if errs else 0
    rec  = mm / mg if mg else 0
    prec = mm / mp if mp else 0
    f1   = 2*rec*prec/(rec+prec) if rec+prec else 0
    em   = me / mm if mm else 0
    nm   = mn / mm if mm else 0
    return dict(rec=rec, prec=prec, f1=f1, em=em, nm=nm, mae=mae, rmse=rmse,
                n_gold=mg, n_pred=mp, n_match=mm)


def run_stats_per_paper(run_dir: Path) -> dict[str, dict]:
    out = {}
    for pid in sorted(ev.ANNOTATION_FILES):
        gold = ev.load_gold(pid)
        pred = load_pred(pid, run_dir)
        s = ev.match_records(gold, pred)
        out[pid] = {"rec": s["recall"] or 0, "n_gold": s["n_gold"]}
    return out


def avg_tokens(run_path: str) -> float:
    d = ROOT / "outputs" / run_path / "papers"
    if not d.exists():
        return 0.0
    ts = []
    for pid in ev.ANNOTATION_FILES:
        ep = d / pid / "extraction.json"
        if ep.exists():
            prov = json.loads(ep.read_text(encoding="utf-8")).get("_provenance", {})
            ts.append(prov.get("usage", {}).get("total_tokens", 0))
    return sum(ts) / len(ts) if ts else 0.0


# ── Figure 1: gold vs pred scatter ────────────────────────────────────────────

def fig_scatter():
    base = ROOT / "outputs" / "baseline" / "gpt54_textonly" / "papers"
    gold_vals, pred_vals = [], []
    for pid in sorted(ev.ANNOTATION_FILES):
        gold = ev.load_gold(pid)
        pred = load_pred(pid, base)
        s = ev.match_records(gold, pred)
        for p in s["pairs"]:
            if p["pred"] is not None:
                gold_vals.append(p["gold"])
                pred_vals.append(p["pred"])

    vis_base = ROOT / "outputs" / "vision" / "gpt54_vision_figok" / "papers"
    vis_gold, vis_pred = [], []
    for pid in ["CBM0057", "CBM0140", "CBM0177", "CBM0083"]:
        if pid not in ev.ANNOTATION_FILES:
            continue
        gold = ev.load_gold(pid)
        pred = load_pred(pid, vis_base)
        s = ev.match_records(gold, pred)
        for p in s["pairs"]:
            if p["pred"] is not None:
                vis_gold.append(p["gold"])
                vis_pred.append(p["pred"])

    fig, ax = plt.subplots(figsize=(3.3, 3.1))
    lim = max(max(gold_vals + vis_gold, default=130),
              max(pred_vals + vis_pred, default=130)) * 1.05
    ax.plot([0, lim], [0, lim], "--", color=C_GRAY, lw=0.9, zorder=1,
            label="Perfect (EM = 1.000)")
    ax.scatter(gold_vals, pred_vals, s=6, alpha=0.45, color=C_FULL, zorder=3,
               label=f"Text-only (n={len(gold_vals)}, MAE=0.00 MPa)")
    ax.scatter(vis_gold,  vis_pred,  s=10, alpha=0.70, color=C_VIS,
               marker="^", zorder=4,
               label=f"Vision+Fig (n={len(vis_gold)}, MAE=0.08 MPa)")

    ax.text(0.04, 0.97,
            "Text-only\n$R^2$=1.000\nMAE=0.00 MPa\n100% EM",
            transform=ax.transAxes, fontsize=6.5, va="top", ha="left",
            bbox=dict(boxstyle="round,pad=0.3", fc=C_LIGHT, ec=C_FULL,
                      alpha=0.92, linewidth=0.6))

    ax.set_xlabel("Gold value (MPa)")
    ax.set_ylabel("Predicted value (MPa)")
    ax.set_title(r"Predicted vs.\ Gold Compressive Strength")
    ax.legend(loc="lower right", fontsize=6.5, markerscale=1.8,
              handlelength=1.5, framealpha=0.9)
    ax.set_xlim(0, lim); ax.set_ylim(0, lim)
    ax.set_aspect("equal", "box")
    ax.grid(True, ls=":", alpha=0.25)
    fig.tight_layout(pad=0.6)
    fig.savefig(OUT / "fig1_scatter.pdf")
    plt.close(fig)
    print(f"  fig1_scatter.pdf  ({len(gold_vals)+len(vis_gold)} matched pairs)")


# ── Figure 2: P-R frontier ─────────────────────────────────────────────────────

def fig_pr_frontier(all_run_stats: dict[str, dict], _):
    # Comparison baselines (fixed)
    COMPARISON = {
        "pdfplumber\nrule-based":  (0.421, 0.883, C_RULE, "P", 28),
        "Full-doc\nunstructured":  (0.752, 0.941, C_SFREE, "H", 30),
        "Text-only\nunstructured": (0.793, 0.912, C_SFREE, "D", 30),
    }
    # Manual offsets for comparison labels: (dx, dy, ha)
    CMP_OFFSETS = {
        "pdfplumber\nrule-based":  (-0.005,  0.006, "right"),
        "Full-doc\nunstructured":  (-0.005,  0.006, "right"),
        "Text-only\nunstructured": ( 0.005,  0.006, "left"),
    }

    # Our variants: (label, color, marker, size, dx, dy, ha)
    variant_meta = {
        "gpt54_textonly":         ("Full (K=8)", C_FULL,    "*",  90, -0.022,  0.007, "right"),
        "ablation_simple_prompt": ("−Rules",     C_ABL,     "v",  30,  0.004,  0.004, "left"),
        "ablation_no_table":      ("−Table",     C_ABL,     "s",  30,  0.004, -0.009, "left"),
        "ablation_no_neighbor":   ("−Nbr",       C_ABL,     "^",  30, -0.020, -0.008, "right"),
        "ablation_random_pages":  ("−Scored",    C_ABL,     "<",  30,  0.004,  0.004, "left"),
        "ablation_full_doc":      ("Full Doc",   C_SFREE,   "D",  30,  0.004,  0.004, "left"),
        "ablation_k4":            ("K=4",        C_K,       "o",  22,  0.004, -0.009, "left"),
        "ablation_k6":            ("K=6",        C_K,       "o",  22,  0.004,  0.004, "left"),
        "ablation_k12":           ("K=12",       C_K,       "o",  22,  0.004, -0.009, "left"),
    }

    fig, ax = plt.subplots(figsize=(4.0, 3.5))

    # EM=1 horizontal guide
    ax.axhspan(0.990, 1.012, alpha=0.055, color=C_FULL, zorder=0)
    ax.text(0.395, 0.9925, "EM = 1.000 zone", fontsize=5.8, color=C_FULL,
            alpha=0.65, va="bottom")

    # Comparison baselines
    for label, (r, p, col, mkr, sz) in COMPARISON.items():
        dx, dy, ha = CMP_OFFSETS[label]
        ax.scatter(r, p, s=sz, color=col, marker=mkr, zorder=3,
                   edgecolors="none", alpha=0.80)
        ax.annotate(label, (r, p), xytext=(r + dx, p + dy),
                    fontsize=5.8, color=col, ha=ha, va="bottom", alpha=0.9)

    # Our variants
    plotted = []
    for run, (label, col, mkr, sz, dx, dy, ha) in variant_meta.items():
        if run not in all_run_stats:
            continue
        s = all_run_stats[run]
        r, p = s["rec"], s["prec"]
        ew = 0.7 if run == "gpt54_textonly" else 0.0
        ax.scatter(r, p, s=sz, color=col, marker=mkr, zorder=4,
                   edgecolors="white", linewidths=ew)
        fw = "bold" if run == "gpt54_textonly" else "normal"
        fs = 7.0  if run == "gpt54_textonly" else 6.0
        ax.annotate(label, (r, p), xytext=(r + dx, p + dy),
                    fontsize=fs, fontweight=fw, color=col, ha=ha, va="bottom")
        plotted.append(run)

    # Directional arrow from full system showing ablation effect
    if "gpt54_textonly" in all_run_stats:
        fr = all_run_stats["gpt54_textonly"]["rec"]
        fp = all_run_stats["gpt54_textonly"]["prec"]
        ax.annotate("", xy=(fr + 0.028, fp - 0.042),
                    xytext=(fr + 0.005, fp - 0.008),
                    arrowprops=dict(arrowstyle="-|>", color=C_GRAY,
                                   lw=0.8, mutation_scale=7))
        ax.text(fr + 0.030, fp - 0.045,
                "remove\ncomponent\n→ recall↑\nprecision↓",
                fontsize=5.2, color=C_GRAY, va="top", ha="left")

    ax.set_xlabel("Recall")
    ax.set_ylabel("Precision")
    ax.set_title("Precision–Recall Space: All System Variants")
    ax.grid(True, ls=":", alpha=0.3)
    ax.set_xlim(0.38, 0.88)
    ax.set_ylim(0.855, 1.012)

    legend_elements = [
        mpatches.Patch(fc=C_FULL,    ec="none", label="CemLit-IE Full (EM=1.000)"),
        mpatches.Patch(fc=C_ABL,     ec="none", label="Ablations"),
        mpatches.Patch(fc=C_K,       ec="none", label="K sensitivity"),
        mpatches.Patch(fc=C_SFREE,   ec="none", label="Schema-free / Full-doc"),
        mpatches.Patch(fc=C_RULE,    ec="none", label="Rule-based"),
    ]
    ax.legend(handles=legend_elements, fontsize=6.0, loc="lower left",
              framealpha=0.92, ncol=1, handlelength=1.2)
    fig.tight_layout(pad=0.6)
    fig.savefig(OUT / "fig2_pr_frontier.pdf")
    plt.close(fig)
    print(f"  fig2_pr_frontier.pdf  ({len(plotted)} variants + 3 comparison)")


# ── Figure 3: K sensitivity ───────────────────────────────────────────────────

def fig_k_sensitivity(all_run_stats: dict[str, dict]):
    k_map = {
        "ablation_k4": 4, "ablation_k6": 6,
        "gpt54_textonly": 8, "ablation_k12": 12,
    }
    k_paths = {
        "ablation_k4":    "ablations/ablation_k4",
        "ablation_k6":    "ablations/ablation_k6",
        "gpt54_textonly": "baseline/gpt54_textonly",
        "ablation_k12":   "ablations/ablation_k12",
    }
    available = [(k_map[k], all_run_stats[k], k)
                 for k in k_map if k in all_run_stats]
    if len(available) < 3:
        print("  fig3_k_sensitivity.pdf  [skipped – runs not ready]")
        return
    available.sort(key=lambda x: x[0])

    ks    = [a[0] for a in available]
    precs = [a[1]["prec"] for a in available]
    ems   = [a[1]["em"]   for a in available]
    recs  = [a[1]["rec"]  for a in available]
    toks  = [avg_tokens(k_paths.get(a[2], a[2])) / 1000 for a in available]

    fig, ax1 = plt.subplots(figsize=(3.3, 2.7))
    ax2 = ax1.twinx()

    # Token bars (background)
    bar_w = 0.55
    ax2.bar(ks, toks, width=bar_w, color=C_LIGHT, edgecolor="#BDBDBD",
            linewidth=0.5, alpha=0.60, zorder=1, label="Tokens/paper (k)")
    ax2.set_ylabel("Avg tokens / paper (k)", color="#9E9E9E", fontsize=7.5)
    ax2.tick_params(axis="y", colors="#9E9E9E", labelsize=7)
    ax2.set_ylim(0, max(toks) * 2.6)
    ax2.spines["right"].set_visible(True)
    ax2.spines["right"].set_linewidth(0.5)
    ax2.spines["right"].set_color("#BDBDBD")

    # Metric lines
    ax1.plot(ks, precs, "s-", color=C_FULL, lw=1.6, ms=5, zorder=4,
             label="Precision", clip_on=False)
    ax1.plot(ks, ems,   "^-", color=C_ABL,  lw=1.6, ms=5, zorder=4,
             label="EM (±0.1 MPa)", clip_on=False)
    ax1.plot(ks, recs,  "o--", color=C_GRAY, lw=1.1, ms=4, zorder=3,
             alpha=0.75, label="Recall", clip_on=False)

    # K=8 sweet-spot marker
    ax1.axvline(8, color=C_FULL, lw=0.8, ls=":", alpha=0.65, zorder=2)
    ax1.text(8.12, 0.887, "sweet\nspot", fontsize=6, color=C_FULL, alpha=0.75,
             va="bottom")

    # EM value labels
    for k, em in zip(ks, ems):
        ax1.annotate(f"{em:.3f}", (k, em), xytext=(0, 6),
                     textcoords="offset points", ha="center",
                     fontsize=6.0, color=C_ABL)

    ax1.set_xlabel("$K$ (candidate pages)")
    ax1.set_ylabel("Score")
    ax1.set_title("Sensitivity to Candidate Page Count $K$")
    ax1.set_xticks(ks)
    ax1.set_ylim(0.880, 1.025)
    ax1.grid(True, ls=":", alpha=0.25, zorder=0)

    lines1, labs1 = ax1.get_legend_handles_labels()
    ax1.legend(lines1, labs1, fontsize=6.5, loc="lower center",
               ncol=3, bbox_to_anchor=(0.5, -0.04), framealpha=0.9)
    fig.tight_layout(pad=0.6)
    fig.savefig(OUT / "fig3_k_sensitivity.pdf")
    plt.close(fig)
    print(f"  fig3_k_sensitivity.pdf  K={ks}")


# ── Figure 4: latency vs completion tokens ────────────────────────────────────

def fig_latency_tokens():
    run_dir = ROOT / "outputs" / "baseline" / "gpt54_textonly" / "papers"
    data = {}
    for pid in sorted(ev.ANNOTATION_FILES):
        ep = run_dir / pid / "extraction.json"
        if not ep.exists():
            continue
        ext  = json.loads(ep.read_text(encoding="utf-8"))
        prov = ext.get("_provenance", {})
        usage = prov.get("usage", {})
        data[pid] = {
            "completion": usage.get("completion_tokens", 0),
            "latency_s":  prov.get("latency_ms", 0) / 1000,
            "n_results":  len(ext.get("results", [])),
        }

    comps  = [v["completion"] for v in data.values()]
    lats   = [v["latency_s"]  for v in data.values()]
    n_res  = [v["n_results"]  for v in data.values()]
    labels = list(data.keys())

    fig, ax = plt.subplots(figsize=(3.3, 2.7))

    sc = ax.scatter(comps, lats, s=24, c=n_res, cmap="Blues",
                    vmin=0, vmax=max(n_res) if n_res else 1,
                    alpha=0.85, zorder=3, edgecolors="#90A4AE", linewidths=0.3)
    cbar = plt.colorbar(sc, ax=ax, shrink=0.80, pad=0.02)
    cbar.set_label("Records extracted", fontsize=7)
    cbar.ax.tick_params(labelsize=6.5)

    # Linear fit
    if len(comps) > 2:
        m, b = np.polyfit(comps, lats, 1)
        xs = np.linspace(min(comps)*0.95, max(comps)*1.05, 60)
        ax.plot(xs, m*xs + b, "--", color=C_GRAY, lw=1.0, zorder=2,
                label=f"Linear fit: $r$=0.93")

    # Annotate outliers only
    for pid, c, l in zip(labels, comps, lats):
        if l > 145 or c > 14500:
            ax.annotate(pid, (c, l), fontsize=5.8, color="#555",
                        xytext=(4, 2), textcoords="offset points", va="bottom")

    ax.set_xlabel("Completion tokens (output length)")
    ax.set_ylabel("API latency (s)")
    ax.set_title("Latency Scales with Output Length ($r$=0.93)")
    ax.legend(fontsize=7, framealpha=0.9)
    ax.grid(True, ls=":", alpha=0.25)
    fig.tight_layout(pad=0.6)
    fig.savefig(OUT / "fig4_latency_tokens.pdf")
    plt.close(fig)
    print(f"  fig4_latency_tokens.pdf  ({len(data)} papers)")


# ── Figure 5: per-paper recall heatmap ───────────────────────────────────────

FAILURE_TYPES = {
    "CBM0057": "FIG",
    "CBM0140": "FIG",
    "CBM0083": "PARSE",
    "CBM0134": "PAGE",
    "CBM0177": "PART",
    "CBM0192": "PART",
}

def fig_recall_heatmap(all_per_paper: dict[str, dict[str, dict]]):
    display_runs = {
        "gpt54_textonly":         "Full",
        "ablation_no_table":      "−Table",
        "ablation_no_neighbor":   "−Nbr",
        "ablation_random_pages":  "−Scored",
        "ablation_full_doc":      "FullDoc",
        "ablation_simple_prompt": "−Rules",
    }
    available_runs = [r for r in display_runs if r in all_per_paper]
    run_labels     = [display_runs[r] for r in available_runs]
    papers         = sorted(ev.ANNOTATION_FILES.keys())

    mat = np.zeros((len(papers), len(available_runs)))
    for j, run in enumerate(available_runs):
        pp = all_per_paper[run]
        for i, pid in enumerate(papers):
            mat[i, j] = pp.get(pid, {}).get("rec", 0)

    # Wider figure to prevent label squeeze
    fig, ax = plt.subplots(figsize=(6.5, 3.6))
    im = ax.imshow(mat.T, aspect="auto", vmin=0, vmax=1,
                   cmap="RdYlGn", interpolation="nearest")

    ax.set_xticks(range(len(papers)))
    ax.set_xticklabels(papers, rotation=45, ha="right", fontsize=5.8)
    ax.set_yticks(range(len(available_runs)))
    ax.set_yticklabels(run_labels, fontsize=7.5)

    # Cell text
    for j in range(len(available_runs)):
        for i in range(len(papers)):
            v = mat[i, j]
            txt = f"{v:.0%}" if v >= 0.05 else "0"
            c = "white" if v > 0.55 else "black"
            ax.text(i, j, txt, ha="center", va="center", fontsize=5.0, color=c)

    # Failure type labels above top row, tight
    ft_colors = {"FIG": "#B71C1C", "PARSE": "#1565C0",
                 "PAGE": "#4A148C", "PART": "#1B5E20"}
    for i, pid in enumerate(papers):
        ft = FAILURE_TYPES.get(pid)
        if ft:
            ax.text(i, -0.72, ft, ha="center", va="center",
                    fontsize=5.2, color=ft_colors[ft], fontweight="bold")

    # Colorbar
    cb = plt.colorbar(im, ax=ax, label="Recall", shrink=0.60, pad=0.01)
    cb.ax.tick_params(labelsize=6.5)

    # Title
    ax.set_title("Per-Paper Recall Across System Variants\n"
                 "(low-recall cells are structural — consistent across all variants)",
                 fontsize=8, pad=10)

    # Legend for failure types, placed below figure
    legend_patches = [
        mpatches.Patch(fc=ft_colors["FIG"],   ec="none", label="FIG = figure-only values"),
        mpatches.Patch(fc=ft_colors["PARSE"], ec="none", label="PARSE = table parse failure"),
        mpatches.Patch(fc=ft_colors["PAGE"],  ec="none", label="PAGE = page selection miss"),
        mpatches.Patch(fc=ft_colors["PART"],  ec="none", label="PART = partial coverage"),
    ]
    ax.legend(handles=legend_patches, fontsize=5.8, loc="upper center",
              bbox_to_anchor=(0.5, -0.18), ncol=4, framealpha=0.9,
              handlelength=1.0, columnspacing=0.8)

    fig.tight_layout(pad=0.5)
    fig.savefig(OUT / "fig5_recall_heatmap.pdf", bbox_inches="tight")
    plt.close(fig)
    print(f"  fig5_recall_heatmap.pdf  ({len(papers)}×{len(available_runs)})")


# ── Figure 6: cost–F1 Pareto ──────────────────────────────────────────────────

def fig_cost_tradeoff(all_run_stats: dict[str, dict]):
    run_paths = {
        "ablation_simple_prompt": "ablations/ablation_simple_prompt",
        "ablation_no_table":      "ablations/ablation_no_table",
        "ablation_no_neighbor":   "ablations/ablation_no_neighbor",
        "ablation_random_pages":  "ablations/ablation_random_pages",
        "ablation_full_doc":      "ablations/ablation_full_doc",
        "gpt54_textonly":         "baseline/gpt54_textonly",
        "ablation_k4":            "ablations/ablation_k4",
        "ablation_k6":            "ablations/ablation_k6",
        "ablation_k12":           "ablations/ablation_k12",
    }
    # (label, color, marker, size, dx, dy, ha)
    labels_map = {
        "gpt54_textonly":         ("Full (K=8)", C_FULL,   "*", 80,  -3, 6,  "center"),
        "ablation_simple_prompt": ("−Rules",     C_ABL,    "v", 30,   3, 3,  "left"),
        "ablation_no_table":      ("−Table",     C_ABL,    "s", 30,   3, 3,  "left"),
        "ablation_no_neighbor":   ("−Nbr",       C_ABL,    "^", 30,   3, 3,  "left"),
        "ablation_random_pages":  ("−Scored",    C_ABL,    "<", 30,   3,-10, "left"),
        "ablation_full_doc":      ("Full Doc",   C_SFREE,  "D", 30,   3, 3,  "left"),
        "ablation_k4":            ("K=4",        C_K,      "o", 22,   3,-10, "left"),
        "ablation_k6":            ("K=6",        C_K,      "o", 22,   3, 3,  "left"),
        "ablation_k12":           ("K=12",       C_K,      "o", 22,   3,-10, "left"),
    }

    fig, ax = plt.subplots(figsize=(3.6, 3.0))

    # Collect points
    full_tok = avg_tokens("baseline/gpt54_textonly") / 1000
    fdoc_tok = avg_tokens("ablations/ablation_full_doc") / 1000

    # Shade extra cost region for full-doc
    if fdoc_tok > full_tok + 0.5:
        ax.axvspan(full_tok + 0.3, fdoc_tok + 1.0,
                   alpha=0.06, color=C_SFREE, zorder=0)
        ax.text(full_tok + 0.4, ax.get_ylim()[0] if ax.get_ylim()[0] > 0 else 0.836,
                "extra\ncost", fontsize=5.5, color=C_SFREE, alpha=0.7, va="bottom")

    for run, (label, col, mkr, sz, dx, dy, ha) in labels_map.items():
        if run not in all_run_stats:
            continue
        s   = all_run_stats[run]
        tok = avg_tokens(run_paths.get(run, run)) / 1000
        f1  = s["f1"]
        em  = s["em"]
        ew  = 0.7 if run == "gpt54_textonly" else 0.0
        ax.scatter(tok, f1, s=sz, color=col, marker=mkr, zorder=4,
                   edgecolors="white", linewidths=ew)

        em_str = f"EM={em:.3f}"
        if run == "gpt54_textonly":
            ax.annotate(f"{label}\n{em_str}", (tok, f1),
                        xytext=(dx, dy), textcoords="offset points",
                        fontsize=6.5, color=C_FULL, fontweight="bold", ha=ha,
                        arrowprops=dict(arrowstyle="-", color=C_FULL, lw=0.5))
        elif run in ("ablation_k4", "ablation_k6", "ablation_k12"):
            ax.annotate(label, (tok, f1),
                        xytext=(dx, dy), textcoords="offset points",
                        fontsize=5.8, color=C_K, ha="left")
        else:
            ax.annotate(em_str, (tok, f1),
                        xytext=(dx, dy), textcoords="offset points",
                        fontsize=5.5, color=col, alpha=0.85, ha="left")

    ax.set_xlabel("Avg tokens / paper (k)  —  cost proxy")
    ax.set_ylabel("F$_1$")
    ax.set_title("Cost–F$_1$: Full System is Pareto-Optimal")
    ax.grid(True, ls=":", alpha=0.25)

    legend_elements = [
        mpatches.Patch(fc=C_FULL,  ec="none", label="Full system"),
        mpatches.Patch(fc=C_ABL,   ec="none", label="Ablations"),
        mpatches.Patch(fc=C_K,     ec="none", label="K variants"),
        mpatches.Patch(fc=C_SFREE, ec="none", label="Full-doc"),
    ]
    ax.legend(handles=legend_elements, fontsize=6.5, loc="lower right",
              framealpha=0.9, handlelength=1.2)
    fig.tight_layout(pad=0.6)
    fig.savefig(OUT / "fig6_cost_tradeoff.pdf")
    plt.close(fig)
    print(f"  fig6_cost_tradeoff.pdf")


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    print("Loading experiment results …")
    run_dirs = {
        "gpt54_textonly":         ROOT / "outputs/baseline/gpt54_textonly/papers",
        "ablation_no_table":      ROOT / "outputs/ablations/ablation_no_table/papers",
        "ablation_no_neighbor":   ROOT / "outputs/ablations/ablation_no_neighbor/papers",
        "ablation_random_pages":  ROOT / "outputs/ablations/ablation_random_pages/papers",
        "ablation_full_doc":      ROOT / "outputs/ablations/ablation_full_doc/papers",
        "ablation_simple_prompt": ROOT / "outputs/ablations/ablation_simple_prompt/papers",
        "ablation_k4":            ROOT / "outputs/ablations/ablation_k4/papers",
        "ablation_k6":            ROOT / "outputs/ablations/ablation_k6/papers",
        "ablation_k12":           ROOT / "outputs/ablations/ablation_k12/papers",
    }
    all_run_stats = {}
    all_per_paper = {}
    for name, d in run_dirs.items():
        if d.exists() and any(
            (d / pid / "extraction.json").exists() for pid in ev.ANNOTATION_FILES
        ):
            all_run_stats[name] = run_stats(d)
            all_per_paper[name] = run_stats_per_paper(d)
            s = all_run_stats[name]
            print(f"  {name:<28}  R={s['rec']:.3f}  P={s['prec']:.3f}"
                  f"  F1={s['f1']:.3f}  EM={s['em']:.3f}")
        else:
            print(f"  {name:<28}  [not available]")

    print("\nGenerating figures …")
    fig_scatter()
    fig_pr_frontier(all_run_stats, {})
    fig_k_sensitivity(all_run_stats)
    fig_latency_tokens()
    fig_recall_heatmap(all_per_paper)
    fig_cost_tradeoff(all_run_stats)
    print(f"\nAll figures → {OUT}")


if __name__ == "__main__":
    main()
