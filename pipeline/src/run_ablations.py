"""
Run ablation experiments. Each variant re-uses the same base config
(config.gpt54_textonly.json) with exactly one component disabled.

Variants:
  full          -- full system (already done; skip unless --force)
  no_table      -- ablation_no_tables=True
  no_neighbor   -- ablation_no_neighbor=True (neighbor_pages effectively 0)
  random_pages  -- ablation_random_pages=True (sequential instead of scored)

Usage:
    cd C:\\...\\CemLit_IE_API_Pipeline_Package
    python src/run_ablations.py [--variant all|no_table|no_neighbor|random_pages] [--force]
"""
from __future__ import annotations
import argparse, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

VARIANTS = {
    # existing ablations
    "no_table":     {"ablation_no_tables": True},
    "no_neighbor":  {"ablation_no_neighbor": True},
    "random_pages": {"ablation_random_pages": True},
    # new baselines
    "full_doc":     {"ablation_full_doc": True},
    "simple_prompt":{"ablation_simple_prompt": True},
    # K sensitivity
    "k4":  {"max_candidate_pages": 4},
    "k6":  {"max_candidate_pages": 6},
    "k12": {"max_candidate_pages": 12},
}

BASE_CONFIG = ROOT / "configs" / "config.gpt54_textonly.json"
MANIFEST    = ROOT / "cbm_manifest_annotated.csv"


def build_config(variant_name: str, overrides: dict) -> Path:
    base = json.loads(BASE_CONFIG.read_text(encoding="utf-8"))
    base.update(overrides)
    out = ROOT / "configs" / f"config.ablation_{variant_name}.json"
    out.write_text(json.dumps(base, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def run_variant(variant_name: str, config_path: Path, force: bool) -> None:
    out_dir = ROOT / "outputs" / "ablations" / f"ablation_{variant_name}"
    if out_dir.exists() and not force:
        n = sum(1 for p in (out_dir / "papers").iterdir()
                if (p / "extraction.json").exists()) if (out_dir / "papers").exists() else 0
        if n >= 20:
            print(f"[{variant_name}] already done ({n} papers). skip (use --force to redo)")
            return

    print(f"\n{'='*60}")
    print(f"Running ablation: {variant_name}")
    print(f"  config: {config_path}")
    print(f"  output: {out_dir}")
    print(f"{'='*60}")

    env = os.environ.copy()
    if not env.get("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY must be set in the environment.")
    env.setdefault("OPENAI_BASE_URL", "https://api.openai.com/v1")

    script = f"""
import sys, json, time
from pathlib import Path
ROOT = Path(r'{ROOT}')
sys.path.insert(0, str(ROOT / 'src'))
from cemlit_pipeline.production import ProductionConfig, process_paper
from cemlit_pipeline.pdf_parser import read_manifest
import csv

config = ProductionConfig.load(Path(r'{config_path}'))
out_dir = Path(r'{out_dir}')
out_dir.mkdir(parents=True, exist_ok=True)
log_path = out_dir / 'run_log.jsonl'

papers = read_manifest(Path(r'{MANIFEST}'))
print(f'Papers: {{len(papers)}}')

results = []
for i, paper in enumerate(papers, 1):
    t0 = time.perf_counter()
    print(f'[{{i}}/{{len(papers)}}] {{paper.paper_id}} ...', flush=True)
    try:
        r = process_paper(paper, out_dir, config, mode='extract', overwrite=True)
    except Exception as exc:
        r = {{'paper_id': paper.paper_id, 'status': 'error', 'error': str(exc)}}
    r['elapsed_seconds'] = round(time.perf_counter() - t0, 1)
    r['position'] = f'{{i}}/{{len(papers)}}'
    results.append(r)
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(r, ensure_ascii=False) + '\\n')
    print(f"  -> {{r.get('status')}} results={{r.get('results','?')}} elapsed={{r['elapsed_seconds']}}s")

(out_dir / 'run_summary.json').write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding='utf-8')
print(f'Done: {{len(results)}} papers -> {{out_dir}}')
"""
    t0 = time.perf_counter()
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
    )
    elapsed = round(time.perf_counter() - t0, 1)
    status = "OK" if result.returncode == 0 else f"FAILED (rc={result.returncode})"
    print(f"\n[{variant_name}] {status} in {elapsed}s")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", default="all",
                        choices=["all", "new_only"] + list(VARIANTS.keys()))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    variants = (VARIANTS if args.variant == "all"
                else {k: v for k, v in VARIANTS.items()
                      if k in ("full_doc", "simple_prompt", "k4", "k6", "k12")}
                if args.variant == "new_only"
                else {args.variant: VARIANTS[args.variant]})
    for name, overrides in variants.items():
        cfg = build_config(name, overrides)
        run_variant(name, cfg, args.force)
    print("\nAll ablation runs done.")


if __name__ == "__main__":
    main()
