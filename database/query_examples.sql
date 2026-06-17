-- Accepted exact table records at 28 days.
SELECT
  p.paper_id,
  p.title,
  r.mixture_original_id,
  r.value_mpa,
  r.age_days,
  r.value_status
FROM strength_results AS r
JOIN papers AS p ON p.paper_id = r.paper_id
WHERE r.review_status = 'accepted'
  AND r.value_status = 'exact_table'
  AND r.age_days = 28;

-- Records that still need expert review.
SELECT
  r.result_id,
  r.paper_id,
  r.mixture_original_id,
  r.value_mpa,
  r.age_days,
  r.value_status,
  r.evidence_ids
FROM strength_results AS r
WHERE r.review_status = 'needs_review';

-- Open review questions.
SELECT
  item_id,
  paper_id,
  priority,
  issue_code,
  question
FROM unresolved_items
WHERE status = 'open'
ORDER BY priority, paper_id;

