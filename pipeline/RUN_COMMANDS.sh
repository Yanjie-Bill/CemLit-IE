#!/usr/bin/env bash
set -euo pipefail

python src/run_production_pipeline.py \
  --manifest example_manifest.csv \
  --out-dir outputs/prepare_test \
  --config config.production.example.json \
  --mode prepare

echo "Prepare mode finished. Inspect outputs/prepare_test before running API extraction."

