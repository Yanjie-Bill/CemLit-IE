PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS papers (
  paper_id TEXT PRIMARY KEY,
  doi TEXT,
  title TEXT NOT NULL,
  journal TEXT,
  year INTEGER,
  source_url TEXT,
  license TEXT,
  open_access_status TEXT CHECK (
    open_access_status IN ('open', 'closed', 'unknown')
  ) DEFAULT 'unknown',
  notes TEXT
);

CREATE TABLE IF NOT EXISTS mixtures (
  mixture_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
  mixture_original_id TEXT NOT NULL,
  binder_type TEXT,
  water_binder_ratio REAL,
  cement_kg_m3 REAL,
  supplementary_materials TEXT,
  aggregate_description TEXT,
  admixture_description TEXT,
  notes TEXT,
  UNIQUE (paper_id, mixture_original_id)
);

CREATE TABLE IF NOT EXISTS evidence (
  evidence_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
  page INTEGER,
  source_type TEXT NOT NULL CHECK (
    source_type IN ('table', 'text', 'figure', 'derived', 'unknown')
  ),
  source_label TEXT,
  excerpt TEXT,
  table_csv_path TEXT,
  figure_path TEXT,
  extraction_method TEXT,
  created_by TEXT
);

CREATE TABLE IF NOT EXISTS strength_results (
  result_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
  mixture_id TEXT NOT NULL REFERENCES mixtures(mixture_id) ON DELETE CASCADE,
  mixture_original_id TEXT NOT NULL,
  property_type TEXT NOT NULL DEFAULT 'compressive_strength',
  value_mpa REAL NOT NULL CHECK (value_mpa >= 0.1 AND value_mpa <= 300.0),
  unit_original TEXT NOT NULL CHECK (unit_original IN ('MPa', 'N/mm^2')),
  age_days REAL NOT NULL CHECK (age_days > 0),
  specimen_type TEXT,
  curing_condition TEXT,
  value_status TEXT NOT NULL CHECK (
    value_status IN ('exact_table', 'explicit_text', 'approx_figure', 'derived')
  ),
  is_approximate INTEGER NOT NULL CHECK (is_approximate IN (0, 1)),
  estimated_error_mpa REAL CHECK (estimated_error_mpa IS NULL OR estimated_error_mpa >= 0),
  review_status TEXT NOT NULL CHECK (
    review_status IN ('accepted', 'needs_review', 'rejected')
  ) DEFAULT 'needs_review',
  evidence_ids TEXT NOT NULL,
  extractor TEXT,
  extraction_date TEXT,
  notes TEXT,
  UNIQUE (paper_id, mixture_original_id, age_days, value_mpa, value_status)
);

CREATE TABLE IF NOT EXISTS unresolved_items (
  item_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
  related_result_id TEXT REFERENCES strength_results(result_id) ON DELETE SET NULL,
  priority TEXT NOT NULL CHECK (priority IN ('high', 'medium', 'low')),
  issue_code TEXT NOT NULL,
  question TEXT NOT NULL,
  evidence_ids TEXT,
  status TEXT NOT NULL CHECK (
    status IN ('open', 'resolved', 'ignored')
  ) DEFAULT 'open',
  resolution_notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_results_paper ON strength_results(paper_id);
CREATE INDEX IF NOT EXISTS idx_results_mix_age ON strength_results(mixture_original_id, age_days);
CREATE INDEX IF NOT EXISTS idx_results_status ON strength_results(review_status, value_status);
CREATE INDEX IF NOT EXISTS idx_evidence_paper ON evidence(paper_id);

