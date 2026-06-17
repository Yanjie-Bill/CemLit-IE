# CemLit-IE Anonymous Release

This repository contains the anonymized data, evaluation files, database schema,
and pipeline code accompanying the EMNLP Industry Track submission
"CemLit-IE: Schema-Constrained LLM Extraction for Traceable Cement Strength
Databases".

## Contents

- `benchmark/`: CBM-20 manifest, evaluation summary, and per-record evaluation
  results used for the reported benchmark.
- `database/`: open SQLite database, CSV exports, data dictionary, SQL schema,
  and query examples.
- `pipeline/`: runnable extraction pipeline, JSON schemas, example
  configuration, and quickstart instructions.
- `journal_batch_v1/`: unannotated 270-paper batch outputs and aggregate
  metrics used for the scalability and cost analysis.

## Reproducibility

Install dependencies:

```bash
pip install -r pipeline/requirements.txt
```

Run the examples in:

```bash
pipeline/QUICKSTART.md
pipeline/RUN_COMMANDS.sh
```

API-based extraction requires an OpenAI-compatible chat-completions endpoint.
Set credentials through environment variables rather than editing source files:

```bash
export OPENAI_API_KEY="..."
export OPENAI_BASE_URL="https://api.openai.com/v1"
```

## Copyright Note

This repository does not redistribute copyrighted source PDFs. It provides
paper identifiers, extracted records, evaluation files, database artifacts, and
reproducibility scripts. Source PDFs should be obtained through the publisher or
institutional access.

## Anonymity Note

This release is prepared for anonymous peer review. Author names, local paths,
institutional paths, and private API endpoints have been removed.
