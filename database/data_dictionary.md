# Data Dictionary

## `papers.csv`

| Field | Meaning |
| --- | --- |
| `paper_id` | Stable local identifier, e.g. `CBM0008`. |
| `doi` | DOI of the source article, when available. |
| `title` | Article title. |
| `journal` | Source journal. |
| `year` | Publication year. |
| `source_url` | Publisher, repository, or landing-page URL. |
| `license` | Article license, if known. |
| `open_access_status` | `open`, `closed`, or `unknown`. |
| `notes` | Curator notes. |

## `mixtures.csv`

| Field | Meaning |
| --- | --- |
| `mixture_id` | Stable database mixture ID. |
| `paper_id` | Foreign key to `papers.paper_id`. |
| `mixture_original_id` | Mixture label as printed in the source paper. |
| `binder_type` | Cement or binder description. |
| `water_binder_ratio` | Water-to-binder ratio, if reported. |
| `cement_kg_m3` | Cement dosage in kg/m3, if reported. |
| `supplementary_materials` | SCMs or replacements, stored as readable text. |
| `aggregate_description` | Aggregate description. |
| `admixture_description` | Chemical admixtures. |
| `notes` | Curator notes. |

## `evidence.csv`

| Field | Meaning |
| --- | --- |
| `evidence_id` | Stable evidence ID referenced by result records. |
| `paper_id` | Foreign key to `papers.paper_id`. |
| `page` | Source page number. |
| `source_type` | `table`, `text`, `figure`, `derived`, or `unknown`. |
| `source_label` | Source label, e.g. `Table 3`, `Figure 5`, or section name. |
| `excerpt` | Short supporting excerpt or cell description. |
| `table_csv_path` | Optional path to extracted table CSV. |
| `figure_path` | Optional path to figure image if redistributable. |
| `extraction_method` | Manual, CemLit-IE text-only, CemLit-IE vision, etc. |
| `created_by` | Curator or extractor identity. |

## `strength_results.csv`

| Field | Meaning |
| --- | --- |
| `result_id` | Stable result ID. |
| `paper_id` | Foreign key to `papers.paper_id`. |
| `mixture_id` | Foreign key to `mixtures.mixture_id`. |
| `mixture_original_id` | Original mixture label, repeated for easy querying. |
| `property_type` | Should be `compressive_strength` for this release. |
| `value_mpa` | Normalized compressive strength in MPa. |
| `unit_original` | Original unit, currently `MPa` or `N/mm^2`. |
| `age_days` | Curing age in days. |
| `specimen_type` | Cube, cylinder, mortar prism, paste sample, etc. |
| `curing_condition` | Curing temperature, RH, water curing, carbonation, etc. |
| `value_status` | `exact_table`, `explicit_text`, `approx_figure`, or `derived`. |
| `is_approximate` | `1` for approximate values, otherwise `0`. |
| `estimated_error_mpa` | Estimated uncertainty for approximate values. |
| `review_status` | `accepted`, `needs_review`, or `rejected`. |
| `evidence_ids` | Pipe-separated evidence IDs, e.g. `E1|E2`. |
| `extractor` | Extraction system or curator. |
| `extraction_date` | ISO date. |
| `notes` | Curator notes. |

## `unresolved_items.csv`

| Field | Meaning |
| --- | --- |
| `item_id` | Stable review item ID. |
| `paper_id` | Foreign key to `papers.paper_id`. |
| `related_result_id` | Optional result under review. |
| `priority` | `high`, `medium`, or `low`. |
| `issue_code` | Validator or curation issue code. |
| `question` | Targeted question for the human reviewer. |
| `evidence_ids` | Pipe-separated supporting evidence IDs. |
| `status` | `open`, `resolved`, or `ignored`. |
| `resolution_notes` | Reviewer resolution notes. |

