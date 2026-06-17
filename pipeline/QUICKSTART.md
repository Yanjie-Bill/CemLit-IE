# Quickstart

## 1. Install

```bash
cd CemLit_IE_API_Pipeline_Package
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Edit Manifest

Open `example_manifest.csv` and replace the PDF path with an absolute path on
your machine.

## 3. Dry Run

```bash
python src/run_production_pipeline.py \
  --manifest example_manifest.csv \
  --out-dir outputs/prepare_test \
  --config config.production.example.json \
  --mode prepare
```

This should create `context_packet.json`, page screenshots, and table CSVs.

## 4. API Run

```bash
export OPENAI_API_KEY="..."

python src/run_production_pipeline.py \
  --manifest example_manifest.csv \
  --out-dir outputs/extract_test \
  --config config.production.example.json \
  --mode extract
```

## 5. Full Run With Verification

```bash
python src/run_production_pipeline.py \
  --manifest example_manifest.csv \
  --out-dir outputs/full_test \
  --config config.production.example.json \
  --mode full
```

## 6. Review Output

Open:

```text
outputs/full_test/review_workbooks/
```

Review yellow cells and `review_queue`.

