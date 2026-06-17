#!/usr/bin/env python3
"""Run the resumable CemLit-IE production pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from cemlit_pipeline.production import ProductionConfig, run_batch


def main() -> None:
    parser = argparse.ArgumentParser(description="Batch extract traceable cement literature records.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--papers-dir", type=Path)
    source.add_argument("--manifest", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--mode", choices=["prepare", "extract", "full"], default="prepare")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    run_batch(
        papers_dir=args.papers_dir,
        manifest=args.manifest,
        out_dir=args.out_dir,
        config=ProductionConfig.load(args.config),
        mode=args.mode,
        limit=args.limit,
        overwrite=args.overwrite,
    )


if __name__ == "__main__":
    main()
