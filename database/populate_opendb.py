"""
populate_opendb.py
------------------
Convert CemLit-IE pipeline extraction results into cemlit-ie-open-db CSV format.

Sources:
  - outputs/baseline/gpt54_textonly/papers/<PID>/extraction.json  (20 papers, text-only)
  - outputs/vision/gpt54_vision_figok/papers/<PID>/extraction.json (6 papers, vision supplement)

Strategy:
  - For papers with recall > 0 in text-only  → use text-only extraction
  - For CBM0057 / CBM0140                   → use vision figok (all results approx_figure)
  - For CBM0177 / CBM0192                   → merge: text-only + vision figok supplemental
  - For CBM0083 / CBM0134                   → text-only only (still partial / page miss)

Output: cemlit-ie-open-db/data/raw/{papers,mixtures,strength_results,evidence,unresolved_items}.csv
Then rebuilds the SQLite.
"""

import json, csv, os, sys, re
from pathlib import Path
from datetime import date

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

# ── paths ──────────────────────────────────────────────────────────────────
REPO = Path(r'C:\Users\mengzehong\Desktop\CemLit_IE_API_Pipeline_Package')
BASELINE = REPO / 'outputs' / 'baseline' / 'gpt54_textonly' / 'papers'
VISION   = REPO / 'outputs' / 'vision' / 'gpt54_vision_figok' / 'papers'
MANIFEST = REPO / 'cbm_manifest_annotated.csv'
OUT_RAW  = REPO / 'cemlit-ie-open-db' / 'cemlit-ie-open-db' / 'data' / 'raw'
BUILD_SCRIPT = REPO / 'cemlit-ie-open-db' / 'cemlit-ie-open-db' / 'scripts' / 'build_sqlite.py'

TODAY = date.today().isoformat()

# ── value_status normalisation ──────────────────────────────────────────────
STATUS_MAP = {
    'exact_table_value':         'exact_table',
    'exact_table':               'exact_table',
    'explicit_text_value':       'explicit_text',
    'explicit_text':             'explicit_text',
    'approximate_figure_value':  'approx_figure',
    'approx_figure':             'approx_figure',
    'approx_figure_value':       'approx_figure',
    'derived':                   'derived',
    'derived_value':             'derived',
}

def norm_status(raw):
    return STATUS_MAP.get(str(raw).lower().strip(), 'explicit_text')

# ── load manifest ────────────────────────────────────────────────────────────
manifest = {}
with open(MANIFEST, encoding='utf-8', errors='replace') as f:
    for row in csv.DictReader(f):
        manifest[row['paper_id']] = row

# ── decide which papers to include and which source to use ──────────────────
# text-only baseline papers
text_papers = sorted(p.name for p in BASELINE.iterdir() if p.is_dir())

# vision supplement: use vision results for these
VISION_ONLY  = {'CBM0057', 'CBM0140'}          # recall=0 in text, vision has results
VISION_MERGE = {'CBM0177', 'CBM0192'}          # text partial, vision adds a few more
# CBM0083 / CBM0134 kept from text-only (minimal results, still partial)

all_papers = text_papers  # start with all 20

# ── accumulators ─────────────────────────────────────────────────────────────
papers_rows   = []
mixture_rows  = []
result_rows   = []
evidence_rows = []
unresolved_rows = []

global_res_n = 0   # running result counter across all papers

def load_extraction(path):
    with open(path, 'rb') as f:
        return json.loads(f.read().decode('utf-8', errors='replace'))

for pid in all_papers:
    # choose source
    use_vision_only  = pid in VISION_ONLY  and (VISION / pid / 'extraction.json').exists()
    use_vision_merge = pid in VISION_MERGE and (VISION / pid / 'extraction.json').exists()

    if use_vision_only:
        sources = [(VISION / pid / 'extraction.json', 'CemLit-IE vision')]
    elif use_vision_merge:
        sources = [
            (BASELINE / pid / 'extraction.json', 'CemLit-IE text-only'),
            (VISION   / pid / 'extraction.json', 'CemLit-IE vision'),
        ]
    else:
        sources = [(BASELINE / pid / 'extraction.json', 'CemLit-IE text-only')]

    # ── papers row ────────────────────────────────────────────────────────
    meta = manifest.get(pid, {})
    doi  = meta.get('doi', '')

    # try to extract title from page 1 text in context_packet
    title = meta.get('title', '').strip()
    if not title:
        cp_path = BASELINE / pid / 'context_packet.json'
        if cp_path.exists():
            cp = json.loads(cp_path.read_bytes().decode('utf-8', errors='replace'))
            pages = cp.get('pages', [])
            if pages:
                p1 = min(pages, key=lambda x: x.get('page', 99))
                text_lines = [l.strip() for l in p1.get('text', '').split('\n') if l.strip()]
                # first non-trivial line (>15 chars) is likely the title
                for line in text_lines:
                    if len(line) > 15:
                        title = line[:250]
                        break
    if not title:
        title = f'{pid} — DOI:{doi}' if doi else pid

    papers_rows.append({
        'paper_id':          pid,
        'doi':               doi,
        'title':             title,
        'journal':           meta.get('journal', 'Construction and Building Materials'),
        'year':              meta.get('year', ''),
        'source_url':        f'https://doi.org/{doi}' if doi else '',
        'license':           'closed',
        'open_access_status':'closed',
        'notes':             '',
    })

    # merge extractions ── deduplicate by (mixture_id, age_days, value_mpa)
    seen_mix   = {}   # mixture_original_id -> mixture record (first seen wins)
    seen_res   = set()  # (mixture_orig, age_days, value_mpa) dedup key
    paper_evs  = []
    paper_ui   = []
    seen_ui    = set()  # dedup unresolved items by (issue_code, target_id)

    ev_id_map  = {}   # old local ev id -> new global ev id

    ev_counter = 1

    for (src_path, extractor_label) in sources:
        if not src_path.exists():
            continue
        d = load_extraction(src_path)
        results   = d.get('results', [])
        mixtures  = d.get('mixtures', [])
        evidences = d.get('evidence', [])
        ui_items  = d.get('unresolved_items', [])

        # remap local evidence ids to global
        for ev in evidences:
            old_id = ev.get('evidence_id', ev.get('id', f'e{ev_counter}'))
            new_id = f'{pid}_E{ev_counter}'
            ev_id_map[old_id] = new_id
            ev_counter += 1
            source_type_raw = ev.get('source_modality', ev.get('source_type', 'unknown'))
            st_map = {'text': 'text', 'table': 'table', 'figure': 'figure',
                      'derived': 'derived', 'unknown': 'unknown'}
            source_type = st_map.get(source_type_raw.lower(), 'unknown')
            paper_evs.append({
                'evidence_id':      new_id,
                'paper_id':         pid,
                'page':             ev.get('page', ''),
                'source_type':      source_type,
                'source_label':     ev.get('source_location', ev.get('source_label', '')),
                'excerpt':          str(ev.get('evidence_text', ev.get('excerpt', '')))[:500],
                'table_csv_path':   '',
                'figure_path':      '',
                'extraction_method': extractor_label,
                'created_by':       'CemLit-IE pipeline',
            })

        # mixtures (dedup by original_id)
        for mx in mixtures:
            mid_orig = mx.get('mixture_original_id') or mx.get('mixture_id', '')
            if not mid_orig or str(mid_orig).strip().lower() in ('none', '', 'null'):
                continue
            mid_orig = str(mid_orig).strip()
            if mid_orig not in seen_mix:
                # build human-readable binder description
                components = mx.get('components', [])
                binders = [c for c in components if c.get('category') == 'binder']
                scms    = [c for c in components if c.get('category') in ('scm', 'supplementary_cementitious')]
                w_b_comp = next((c for c in components if 'water' in c.get('component_standard','').lower()
                                 and c.get('unit','') in ('', 'ratio', None)), None)
                cement_comp = next((c for c in components if 'cement' in c.get('component_standard','').lower()
                                    and c.get('unit','') == 'kg/m3'), None)

                binder_desc = ', '.join(
                    f"{c.get('component_standard','')} {c.get('amount','')} {c.get('unit','')}".strip()
                    for c in binders if c.get('component_standard')
                ) or mx.get('description', '')[:100]

                scm_desc = ', '.join(
                    f"{c.get('component_standard','')} {c.get('amount','')} {c.get('unit','')}".strip()
                    for c in scms if c.get('component_standard')
                ) or ''

                seen_mix[mid_orig] = {
                    'mixture_id':            f'{pid}_{mid_orig}',
                    'paper_id':              pid,
                    'mixture_original_id':   mid_orig,
                    'binder_type':           binder_desc[:200],
                    'water_binder_ratio':    w_b_comp.get('amount', '') if w_b_comp else '',
                    'cement_kg_m3':          cement_comp.get('amount', '') if cement_comp else '',
                    'supplementary_materials': scm_desc[:200],
                    'aggregate_description': mx.get('description', '')[:200],
                    'admixture_description': '',
                    'notes':                 '',
                }

        # results
        for r in results:
            mid_orig = r.get('mixture_original_id') or r.get('mixture_id', '')
            # skip records with truly no identifiable mixture
            if not mid_orig or str(mid_orig).strip().lower() in ('none', '', 'null'):
                continue
            mid_orig = str(mid_orig).strip()
            val      = r.get('value', r.get('value_mpa'))
            age      = r.get('age_days')
            vs_raw   = r.get('value_status', 'explicit_text')
            vs       = norm_status(vs_raw)

            # skip invalid values
            try:
                val_f = float(val)
                age_f = float(age)
            except (TypeError, ValueError):
                continue
            if not (0.1 <= val_f <= 300.0) or age_f <= 0:
                continue

            dedup_key = (mid_orig, age_f, round(val_f, 2))
            if dedup_key in seen_res:
                continue
            seen_res.add(dedup_key)

            global_res_n += 1
            result_id = f'{pid}_R{global_res_n:04d}'

            # map evidence ids
            raw_ev_ids = r.get('evidence_ids', [])
            mapped_ev_ids = [ev_id_map.get(e, e) for e in raw_ev_ids if e]
            ev_str = '|'.join(mapped_ev_ids) if mapped_ev_ids else ''

            is_approx   = 1 if r.get('is_approximate') or vs == 'approx_figure' else 0
            err_mpa     = r.get('estimated_error_mpa', '')
            if err_mpa is None:
                err_mpa = ''

            unit = r.get('unit_original', r.get('unit', 'MPa'))
            if unit not in ('MPa', 'N/mm^2'):
                unit = 'MPa'

            result_rows.append({
                'result_id':            result_id,
                'paper_id':             pid,
                'mixture_id':           f'{pid}_{mid_orig}',
                'mixture_original_id':  mid_orig,
                'property_type':        'compressive_strength',
                'value_mpa':            val_f,
                'unit_original':        unit,
                'age_days':             age_f,
                'specimen_type':        r.get('specimen_type', ''),
                'curing_condition':     r.get('curing_condition', ''),
                'value_status':         vs,
                'is_approximate':       is_approx,
                'estimated_error_mpa':  err_mpa,
                'review_status':        'needs_review' if is_approx else 'accepted',
                'evidence_ids':         ev_str,
                'extractor':            extractor_label,
                'extraction_date':      TODAY,
                'notes':                '',
            })

        # unresolved
        for i, ui in enumerate(ui_items, 1):
            key = (ui.get('reason_code', ui.get('issue_code', '')),
                   str(ui.get('target_id', ui.get('question', '')) or '')[:60])
            if key in seen_ui:
                continue
            seen_ui.add(key)
            uid = f'{pid}_U{len(paper_ui)+1:03d}'
            priority = ui.get('priority', 'medium')
            if priority not in ('high', 'medium', 'low'):
                priority = 'medium'
            paper_ui.append({
                'item_id':            uid,
                'paper_id':           pid,
                'related_result_id':  '',
                'priority':           priority,
                'issue_code':         ui.get('reason_code', ui.get('issue_code', 'REVIEW')),
                'question':           str(ui.get('question', ''))[:500],
                'evidence_ids':       '',
                'status':             'open',
                'resolution_notes':   '',
            })

    mixture_rows.extend(seen_mix.values())
    evidence_rows.extend(paper_evs)
    unresolved_rows.extend(paper_ui)

# ── write CSVs ──────────────────────────────────────────────────────────────
def write_csv(path, fieldnames, rows):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    print(f'  wrote {len(rows):>5} rows → {path.name}')

print(f'\nWriting to {OUT_RAW}')
write_csv(OUT_RAW / 'papers.csv',
    ['paper_id','doi','title','journal','year','source_url','license','open_access_status','notes'],
    papers_rows)
write_csv(OUT_RAW / 'mixtures.csv',
    ['mixture_id','paper_id','mixture_original_id','binder_type','water_binder_ratio',
     'cement_kg_m3','supplementary_materials','aggregate_description','admixture_description','notes'],
    mixture_rows)
write_csv(OUT_RAW / 'strength_results.csv',
    ['result_id','paper_id','mixture_id','mixture_original_id','property_type','value_mpa',
     'unit_original','age_days','specimen_type','curing_condition','value_status','is_approximate',
     'estimated_error_mpa','review_status','evidence_ids','extractor','extraction_date','notes'],
    result_rows)
write_csv(OUT_RAW / 'evidence.csv',
    ['evidence_id','paper_id','page','source_type','source_label','excerpt',
     'table_csv_path','figure_path','extraction_method','created_by'],
    evidence_rows)
write_csv(OUT_RAW / 'unresolved_items.csv',
    ['item_id','paper_id','related_result_id','priority','issue_code','question',
     'evidence_ids','status','resolution_notes'],
    unresolved_rows)

print(f'\nSummary:')
print(f'  papers:       {len(papers_rows)}')
print(f'  mixtures:     {len(mixture_rows)}')
print(f'  results:      {len(result_rows)}')
print(f'  evidence:     {len(evidence_rows)}')
print(f'  unresolved:   {len(unresolved_rows)}')
