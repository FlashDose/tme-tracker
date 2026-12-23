"""Single place that reads and writes data/papers.json and cache/abstracts.json.

papers.json is a dict keyed by lower-case DOI, or "pmid:<id>" when there is no DOI.
Tests redirect PAPERS and ABSTRACTS to a temporary directory.
"""
import json
import os
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAPERS = ROOT / "data" / "papers.json"
ABSTRACTS = ROOT / "cache" / "abstracts.json"

# Written by scoring only. Fetching never sets or overwrites these.
SCORE_FIELDS = frozenset({
    "status", "basis", "scores", "labels", "selected", "summary_en", "summary_zh",
    "rules_version", "model", "relevance", "scored_at", "score_total", "error"})
# A lower-priority source can only fill empty fields of a higher-priority record.
SOURCE_PRIORITY = {"pubmed": 2, "crossref": 1, "preprint": 1}
EMPTY = (None, "", [], {})


def load_json(path, default):
    """Return the parsed file, or `default` when it does not exist."""
    path = Path(path)
    return json.loads(path.read_text("utf-8")) if path.exists() else default


def save_json(path, data):
    """Write atomically: a failure leaves the old file untouched."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", "utf-8")
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def load_papers():
    """Load all papers; records saved before `source` and `status` existed get the defaults."""
    papers = load_json(PAPERS, {})
    for paper in papers.values():
        paper.setdefault("source", "pubmed")
        paper.setdefault("status", "pending")
    return papers


def save_papers(papers):
    save_json(PAPERS, papers)


def load_abstracts():
    return load_json(ABSTRACTS, {})


def save_abstracts(abstracts):
    save_json(ABSTRACTS, abstracts)


def normalize_doi(doi):
    doi = (doi or "").strip().lower()
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi).strip()


def key_for(record):
    """Lower-case DOI, or "pmid:<id>" when there is no DOI."""
    doi = normalize_doi(record.get("doi"))
    if doi:
        return doi
    pmid = str(record.get("pmid") or "").strip()
    if not pmid:
        raise ValueError("record has neither DOI nor PMID")
    return "pmid:" + pmid


def rekey(d, old, new):
    """Move d[old] to d[new] without replacing a non-empty value already at `new`."""
    if old == new or old not in d:
        return
    value = d.pop(old)
    if d.get(new) in EMPTY:
        d[new] = value


def _priority(record):
    return SOURCE_PRIORITY.get(record.get("source") or "pubmed", 0)


def _progress(record):
    """How far scoring got, to choose which copy of the score fields to keep."""
    status = record.get("status")
    if status in (None, "", "pending"):
        rank = 0
    else:
        rank = 1 if status == "error" else 2
    return rank, sum(1 for f in SCORE_FIELDS if record.get(f) not in EMPTY)


def _combine(base, new):
    """Add bibliographic fields of `new` to `base` following the source priority."""
    wins = not base or _priority(new) >= _priority(base)
    out = dict(base)
    for field, value in new.items():
        if field in SCORE_FIELDS or field in ("tracks", "first_seen", "source"):
            continue
        if field not in out or (value not in EMPTY and (wins or out[field] in EMPTY)):
            out[field] = value
    out["tracks"] = sorted(set(base.get("tracks") or []) | set(new.get("tracks") or []))
    out["source"] = (new if wins else base).get("source") or "pubmed"
    return out


def merge(papers, record, today=None, abstracts=None):
    """Merge one bibliographic record into `papers` and return (key, is_new).

    The key can differ from the one the paper had before (DOI added or corrected).
    Pass `abstracts` to move cached abstracts to the new key at the same time.
    `record` is not modified.
    """
    record = dict(record, doi=normalize_doi(record.get("doi")))
    record["source"] = record.get("source") or "pubmed"
    wanted, pmid = key_for(record), str(record.get("pmid") or "")

    # Every stored entry that is this paper: same key, or same PMID under another key.
    found = [wanted] if wanted in papers else []
    if pmid:
        found += [k for k, p in papers.items() if k != wanted and str(p.get("pmid") or "") == pmid]

    old = {}
    for k in sorted(found, key=lambda k: -_priority(papers[k])):  # stable: `wanted` wins ties
        old = _combine(papers[k], {}) if not old else _fill(old, papers[k])
    if found:
        scored = papers[max(found, key=lambda k: _progress(papers[k]))]
        old = {f: v for f, v in old.items() if f not in SCORE_FIELDS}
        old.update({f: v for f, v in scored.items() if f in SCORE_FIELDS})

    merged = _combine(old, record)
    seen = [papers[k]["first_seen"] for k in found if papers[k].get("first_seen")]
    merged["first_seen"] = min(seen) if seen else (today or date.today().isoformat())
    merged.setdefault("status", "pending")

    key = key_for(merged)
    for k in found:
        del papers[k]
        if abstracts is not None:
            rekey(abstracts, k, key)
    papers[key] = merged
    return key, not found


def _fill(first, other):
    """Fill the gaps of `first` with a duplicate entry of equal or lower priority."""
    out = dict(first)
    for field, value in other.items():
        if out.get(field) in EMPTY:
            out[field] = value
    out["tracks"] = sorted(set(first.get("tracks") or []) | set(other.get("tracks") or []))
    return out
