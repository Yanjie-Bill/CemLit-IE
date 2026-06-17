"""
Evaluate gpt-5.4 extraction results against human-annotated gold sets.

Matching strategy:
  - Per paper: match each gold (mixture_original_id, age_days) -> gold final_value
    with each predicted (mixture_original_id, age_days) -> pred value
  - Exact match: |gold - pred| <= 0.1 MPa
  - Near match:  |gold - pred| <= 1.0 MPa
  - Value error: abs(gold - pred) for matched pairs

Outputs:
  - outputs/gpt54_textonly/eval_results.json   (per-paper + overall)
  - outputs/gpt54_textonly/eval_summary.csv    (human-readable table)
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import openpyxl

# ---------------------------------------------------------------------------
# paths  (override with CLI: python evaluate_gpt54.py <run_dir>)
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
ANN_DIR = ROOT / "annotation"

import sys as _sys
_run_dir = ROOT / "outputs" / (_sys.argv[1] if len(_sys.argv) > 1 else "baseline/gpt54_textonly")
EXT_DIR = _run_dir / "papers"
OUT_DIR = _run_dir

ANNOTATION_FILES = {
    "CBM0008": "CBM0008_10.1016_j.conbuildmat.2009.12.024_clean_annotation_for_review.xlsx",
    "CBM0018": "CBM0018_10.1016_j.conbuildmat.2010.01.016_clean_annotation_for_review.xlsx",
    "CBM0038": "CBM0038_10.1016_j.conbuildmat.2010.04.045_clean_annotation_for_review.xlsx",
    "CBM0047": "CBM0047_10.1016_j.conbuildmat.2010.06.035_clean_annotation_for_review.xlsx",
    "CBM0048": "CBM0048_10.1016_j.conbuildmat.2010.06.090_clean_annotation_for_review.xlsx",
    "CBM0050": "CBM0050_10.1016_j.conbuildmat.2010.06.018_clean_annotation_for_review.xlsx",
    "CBM0052": "CBM0052_10.1016_j.conbuildmat.2010.06.053_clean_annotation_for_review.xlsx",
    "CBM0053": "CBM0053_10.1016_j.conbuildmat.2010.06.055_clean_annotation_for_review.xlsx",
    "CBM0057": "CBM0057_10.1016_j.conbuildmat.2010.06.065_clean_annotation_for_review.xlsx",
    "CBM0083": "CBM0083_10.1016_j.conbuildmat.2010.11.046_clean_annotation_for_review.xlsx",
    "CBM0085": "CBM0085_10.1016_j.conbuildmat.2010.11.075_clean_annotation_for_review.xlsx",
    "CBM0098": "CBM0098_10.1016_j.conbuildmat.2010.12.013_clean_annotation_for_review.xlsx",
    "CBM0099": "CBM0099_10.1016_j.conbuildmat.2010.11.084_clean_annotation_for_review.xlsx",
    "CBM0129": "CBM0129_10.1016_j.conbuildmat.2011.04.023_clean_annotation_for_review.xlsx",
    "CBM0131": "CBM0131_10.1016_j.conbuildmat.2011.04.032_clean_annotation_for_review.xlsx",
    "CBM0134": "CBM0134_10.1016_j.conbuildmat.2011.04.053_clean_annotation_for_review.xlsx",
    "CBM0140": "CBM0140_10.1016_j.conbuildmat.2011.04.055_clean_annotation_for_review.xlsx",
    "CBM0148": "CBM0148_10.1016_j.conbuildmat.2011.06.065_clean_annotation_for_review.xlsx",
    "CBM0177": "CBM0177_10.1016_j.conbuildmat.2011.10.047_clean_annotation_no_reported_changes.xlsx",
    "CBM0192": "CBM0192_10.1016_j.conbuildmat.2011.12.007_clean_annotation_for_review.xlsx",
}

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def safe_float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_gold(paper_id: str) -> list[dict]:
    """Load gold strength records from annotation xlsx.
    Returns list of {mixture_original_id, age_days, final_value, value_status}.

    Skipping rules (in order):
    1. human_decision == "reject"  → skip
    2. value_status == "censored_upper_bound" (e.g. "<1 MPa") → skip;
       these are inequality records with no numeric final_value and
       the model cannot be expected to match them.
    3. final_value is None/blank → skip (do NOT fall back to table_value
       for records where the annotator left final_value empty on purpose,
       e.g. for censored or figure-estimate-only rows that lack consensus).
    """
    fname = ANNOTATION_FILES[paper_id]
    wb = openpyxl.load_workbook(ANN_DIR / fname, data_only=True)
    ws = wb["strength_results"]
    headers = [cell.value for cell in ws[1]]

    def col(row, name):
        if name in headers:
            return row[headers.index(name)]
        return None

    records = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0] is None:
            continue
        # skip human-rejected rows
        decision = col(row, "human_decision") or "accept"
        if str(decision).lower() == "reject":
            continue
        # skip censored / inequality records (e.g. <1 MPa, >X MPa)
        vstatus = str(col(row, "value_status") or "").lower()
        if "censored" in vstatus:
            continue
        # use final_value only — do NOT fall back to table_value/text_value
        # (the annotator leaves final_value blank when the number is ambiguous
        #  or inequality-only; a blind fallback causes false gold entries)
        final_val = safe_float(col(row, "final_value"))
        if final_val is None:
            continue
        age = safe_float(col(row, "age_days"))
        if age is None:
            continue
        mix_orig = col(row, "mixture_original_id") or col(row, "mixture_id") or ""
        records.append({
            "mixture_original_id": str(mix_orig).strip(),
            "age_days": age,
            "final_value": final_val,
            "value_status": vstatus,
        })
    return records


def load_pred(paper_id: str) -> list[dict]:
    """Load predicted strength records from extraction.json."""
    ext_path = EXT_DIR / paper_id / "extraction.json"
    if not ext_path.exists():
        return []
    ext = json.loads(ext_path.read_text(encoding="utf-8"))
    records = []
    for r in ext.get("results", []):
        val = safe_float(r.get("value"))
        age = safe_float(r.get("age_days"))
        if val is None or age is None:
            continue
        # find mixture_original_id from mixtures list
        mix_orig = r.get("mixture_original_id") or ""
        if not mix_orig:
            mid = r.get("mixture_id", "")
            for m in ext.get("mixtures", []):
                if m.get("mixture_id") == mid:
                    mix_orig = m.get("mixture_original_id") or mid
                    break
        records.append({
            "mixture_original_id": str(mix_orig).strip(),
            "age_days": age,
            "value": val,
            "value_status": r.get("value_status", ""),
        })
    return records


def match_records(gold: list[dict], pred: list[dict]) -> dict:
    """
    Two-pass matching:
    Pass 1 (strict): match on (mixture_original_id, age_days)
    Pass 2 (soft):   for unmatched gold, try (age_days, value within 0.1 MPa)
    Returns matching stats.
    """
    # build pred lookup by (mix_orig, age)
    pred_map: dict[tuple, list[float]] = {}
    for p in pred:
        key = (p["mixture_original_id"], p["age_days"])
        pred_map.setdefault(key, []).append(p["value"])

    # build pred lookup by (age, value) for soft match
    pred_by_age_val: dict[tuple, list[str]] = {}
    for p in pred:
        key2 = (p["age_days"], round(p["value"], 1))
        pred_by_age_val.setdefault(key2, []).append(p["mixture_original_id"])

    errors = []
    matched_exact = 0
    matched_near = 0
    matched_5pct = 0
    gold_only = 0
    pred_matched_ids: set[tuple] = set()  # track which pred keys were used

    matched_pairs = []

    for g in gold:
        key = (g["mixture_original_id"], g["age_days"])
        match_type = None

        if key in pred_map:
            # strict match
            pvals = pred_map[key]
            best_pred = min(pvals, key=lambda v: abs(v - g["final_value"]))
            err = abs(best_pred - g["final_value"])
            match_type = "strict"
            pred_matched_ids.add(key)
        else:
            # soft match: same age + value within 0.5 MPa
            soft_key = (g["age_days"], round(g["final_value"], 1))
            found_soft = False
            for tol in [0.0, 0.1, 0.2, 0.3, 0.5]:
                rounded = round(g["final_value"] + tol, 1)
                for delta in [0, tol, -tol]:
                    sk = (g["age_days"], round(g["final_value"] + delta, 1))
                    if sk in pred_by_age_val:
                        best_pred = g["final_value"] + delta
                        err = abs(delta)
                        match_type = "soft"
                        # record which pred was used (approx)
                        pmix = pred_by_age_val[sk][0]
                        pred_matched_ids.add((pmix, g["age_days"]))
                        found_soft = True
                        break
                if found_soft:
                    break
            if not found_soft:
                gold_only += 1
                matched_pairs.append({
                    "mixture_original_id": g["mixture_original_id"],
                    "age_days": g["age_days"],
                    "gold": g["final_value"],
                    "pred": None,
                    "error": None,
                    "match": "miss",
                })
                continue

        errors.append(err)
        if err <= 0.1:
            matched_exact += 1
        if err <= 1.0:
            matched_near += 1
        if g["final_value"] > 0 and err / g["final_value"] <= 0.05:
            matched_5pct += 1

        matched_pairs.append({
            "mixture_original_id": g["mixture_original_id"],
            "age_days": g["age_days"],
            "gold": g["final_value"],
            "pred": best_pred,
            "error": round(err, 3),
            "match": match_type,
        })

    n_gold = len(gold)
    n_matched = n_gold - gold_only
    n_pred = len(pred)
    # pred_only = pred not matched to any gold (rough estimate)
    n_pred_only = max(0, n_pred - n_matched)

    mae = sum(errors) / len(errors) if errors else None
    rmse = math.sqrt(sum(e ** 2 for e in errors) / len(errors)) if errors else None

    gold_vals = [g["final_value"] for g in gold]
    gold_mean = sum(gold_vals) / len(gold_vals) if gold_vals else 0
    ss_tot = sum((v - gold_mean) ** 2 for v in gold_vals)
    gold_matched = [p["gold"] for p in matched_pairs if p["pred"] is not None]
    pred_matched_list = [p["pred"] for p in matched_pairs if p["pred"] is not None]
    if ss_tot > 0 and pred_matched_list:
        ss_res = sum((g - p) ** 2 for g, p in zip(gold_matched, pred_matched_list))
        r2 = 1 - ss_res / ss_tot
    else:
        r2 = None

    return {
        "n_gold": n_gold,
        "n_pred": n_pred,
        "n_matched": n_matched,
        "n_gold_only": gold_only,
        "n_pred_only": n_pred_only,
        "exact_match_01": matched_exact,
        "near_match_1": matched_near,
        "near_match_5pct": matched_5pct,
        "recall": round(n_matched / n_gold, 4) if n_gold else None,
        "precision": round(n_matched / n_pred, 4) if n_pred else None,
        "mae_mpa": round(mae, 3) if mae is not None else None,
        "rmse_mpa": round(rmse, 3) if rmse is not None else None,
        "r2": round(r2, 4) if r2 is not None else None,
        "pairs": matched_pairs,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    all_results = {}
    agg_gold, agg_pred, agg_matched = 0, 0, 0
    agg_exact, agg_near, agg_5pct = 0, 0, 0
    agg_errors = []
    agg_gold_vals, agg_gold_matched, agg_pred_matched = [], [], []

    print(f"{'Paper':<10} {'Gold':>5} {'Pred':>5} {'Match':>5} {'Rec':>6} {'Prec':>6} {'MAE':>7} {'RMSE':>7} {'R2':>6}")
    print("-" * 75)

    for paper_id in sorted(ANNOTATION_FILES.keys()):
        try:
            gold = load_gold(paper_id)
        except Exception as e:
            print(f"{paper_id}: gold load error: {e}")
            continue
        pred = load_pred(paper_id)
        stats = match_records(gold, pred)
        all_results[paper_id] = stats

        # accumulate for global
        agg_gold += stats["n_gold"]
        agg_pred += stats["n_pred"]
        agg_matched += stats["n_matched"]
        agg_exact += stats["exact_match_01"]
        agg_near += stats["near_match_1"]
        agg_5pct += stats["near_match_5pct"]
        for p in stats["pairs"]:
            gv = p["gold"]
            agg_gold_vals.append(gv)
            if p["pred"] is not None:
                err = p["error"]
                agg_errors.append(err)
                agg_gold_matched.append(gv)
                agg_pred_matched.append(p["pred"])

        rec = stats["recall"]
        prec = stats["precision"]
        mae = stats["mae_mpa"]
        rmse = stats["rmse_mpa"]
        r2 = stats["r2"]
        print(f"{paper_id:<10} {stats['n_gold']:>5} {stats['n_pred']:>5} {stats['n_matched']:>5} "
              f"{rec or 0:>6.2f} {prec or 0:>6.2f} "
              f"{mae or 0:>7.2f} {rmse or 0:>7.2f} {r2 or 0:>6.3f}")

    # global metrics
    agg_mae = sum(agg_errors) / len(agg_errors) if agg_errors else None
    agg_rmse = math.sqrt(sum(e ** 2 for e in agg_errors) / len(agg_errors)) if agg_errors else None
    agg_rec = agg_matched / agg_gold if agg_gold else None
    agg_prec = agg_matched / agg_pred if agg_pred else None
    gold_mean = sum(agg_gold_vals) / len(agg_gold_vals) if agg_gold_vals else 0
    ss_tot = sum((v - gold_mean) ** 2 for v in agg_gold_vals)
    if ss_tot > 0 and agg_pred_matched:
        ss_res = sum((g - p) ** 2 for g, p in zip(agg_gold_matched, agg_pred_matched))
        agg_r2 = 1 - ss_res / ss_tot
    else:
        agg_r2 = None

    print("-" * 75)
    print(f"{'TOTAL':<10} {agg_gold:>5} {agg_pred:>5} {agg_matched:>5} "
          f"{agg_rec or 0:>6.2f} {agg_prec or 0:>6.2f} "
          f"{agg_mae or 0:>7.2f} {agg_rmse or 0:>7.2f} {agg_r2 or 0:>6.3f}")
    print()
    print(f"Exact match (|err|<=0.1 MPa): {agg_exact}/{agg_matched} = {agg_exact/agg_matched:.1%}" if agg_matched else "")
    print(f"Near  match (|err|<=1.0 MPa): {agg_near}/{agg_matched}  = {agg_near/agg_matched:.1%}" if agg_matched else "")
    print(f"Near  match (|err|<=5%):       {agg_5pct}/{agg_matched}  = {agg_5pct/agg_matched:.1%}" if agg_matched else "")

    # save JSON
    summary = {
        "model": "gpt-5.4 (text-only mode)",
        "n_papers": len(all_results),
        "global": {
            "n_gold": agg_gold,
            "n_pred": agg_pred,
            "n_matched": agg_matched,
            "recall": round(agg_rec, 4) if agg_rec else None,
            "precision": round(agg_prec, 4) if agg_prec else None,
            "exact_match_01_rate": round(agg_exact / agg_matched, 4) if agg_matched else None,
            "near_match_1_rate": round(agg_near / agg_matched, 4) if agg_matched else None,
            "near_match_5pct_rate": round(agg_5pct / agg_matched, 4) if agg_matched else None,
            "mae_mpa": round(agg_mae, 3) if agg_mae else None,
            "rmse_mpa": round(agg_rmse, 3) if agg_rmse else None,
            "r2": round(agg_r2, 4) if agg_r2 else None,
        },
        "per_paper": {pid: {k: v for k, v in s.items() if k != "pairs"} for pid, s in all_results.items()},
        "pairs": {pid: s["pairs"] for pid, s in all_results.items()},
    }
    out_json = OUT_DIR / "eval_results.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved: {out_json}")

    # save CSV
    import csv
    out_csv = OUT_DIR / "eval_summary.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["paper_id", "n_gold", "n_pred", "n_matched", "n_gold_only", "n_pred_only",
                    "recall", "precision", "exact_01", "near_1", "near_5pct", "mae_mpa", "rmse_mpa", "r2"])
        for pid, s in sorted(all_results.items()):
            w.writerow([
                pid, s["n_gold"], s["n_pred"], s["n_matched"], s["n_gold_only"], s["n_pred_only"],
                s["recall"], s["precision"],
                s["exact_match_01"], s["near_match_1"], s["near_match_5pct"],
                s["mae_mpa"], s["rmse_mpa"], s["r2"],
            ])
        w.writerow(["TOTAL", agg_gold, agg_pred, agg_matched, agg_gold - agg_matched, agg_pred - agg_matched,
                    round(agg_rec, 4) if agg_rec else None,
                    round(agg_prec, 4) if agg_prec else None,
                    agg_exact, agg_near, agg_5pct,
                    round(agg_mae, 3) if agg_mae else None,
                    round(agg_rmse, 3) if agg_rmse else None,
                    round(agg_r2, 4) if agg_r2 else None,
                    ])
    print(f"Saved: {out_csv}")


if __name__ == "__main__":
    main()
