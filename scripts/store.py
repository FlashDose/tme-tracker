"""Single place that reads and writes data/papers.json and cache/abstracts.json.

papers.json is a dict keyed by lower-case DOI, or "pmid:<id>" when there is no DOI.
Tests redirect PAPERS and ABSTRACTS to a temporary directory.

Fields added for the extra sources:
  has_abstract   an abstract was available when the record was fetched (cache/ is not kept
                 between GitHub runs, so this cannot be read from the cache)
  retracted      true for retracted papers and withdrawn preprints (absent otherwise)
  preprint_of    on the PREPRINT record: key of its published version in this file
  published_as   on the PUBLISHED record: key of its preprint in this file ("appeared as")
  published_ref  on a preprint: "pmid:<id>" of the published version named by Europe PMC
  preprint_ref   on a published record: DOI of its preprint named by Crossref
  no_abstract_expired  status was set to "unscored" because no abstract arrived in time
preprint_of and published_as are recomputed by link_preprints() on every run.
"""
import contextlib
import fcntl
import json
import os
import re
import time
import unicodedata
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAPERS = ROOT / "data" / "papers.json"
ABSTRACTS = ROOT / "cache" / "abstracts.json"

# Written by scoring only. Fetching never sets or overwrites these.
SCORE_FIELDS = frozenset({
    "status", "basis", "scores", "labels", "selected", "summary_en", "summary_zh",
    "rules_version", "model", "relevance", "scored_at", "score_total", "error",
    "kind", "title_zh", "reasons_zh", "summary_checked", "check_failures"})
# A lower-priority source can only fill empty fields of a higher-priority record.
SOURCE_PRIORITY = {"pubmed": 2, "crossref": 1, "preprint": 1}
EMPTY = (None, "", [], {})
DEFAULTS = {"pmid": "", "doi": "", "pmcid": "", "title": "", "journal": "", "authors": [],
            "types": [], "entered": "", "tracks": [], "has_abstract": False}
TRUE_WINS = ("has_abstract", "retracted")  # once true, a later record cannot undo it
UNSCORED_AFTER_DAYS = 14
# News, comment and "research watch" pieces that carry an ordinary article type.
NEWS_DOI = re.compile(r"10\.1038/d41586-|10\.1158/2159-8290\.cd-(?:n[a-z]|rw|iti)\d", re.I)
NEWS_TYPES = frozenset({"News", "Editorial"})
NOT_REVIEWED_TYPES = frozenset({"Comment", "Letter"})
PREPRINT_SERVERS = ("biorxiv", "medrxiv")
# "RETRACTED"/"WITHDRAWN" in capitals, or followed by a colon or closing bracket.
RETRACTED_TITLE = re.compile(r"^\s*\[?(?:(?:RETRACTED|WITHDRAWN)\b|(?i:retracted|withdrawn)(?i:\s+article)?\s*[:\]])")


LOCK_WAIT = 60  # seconds to wait for another fetch or scoring process


class Busy(Exception):
    """Another process is working on data/."""


@contextlib.contextmanager
def exclusive():
    """Let one process at a time change data/. The system drops the lock if the process dies."""
    path = ABSTRACTS.parent / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Busy("另一个抓取或打分程序正在运行，本次没有开始。等它结束后再试。") from None
                time.sleep(0.5)
        yield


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
    return re.sub(r"^((https?://)?((dx|www)\.)?doi\.org/|doi:)", "", doi).strip()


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
    _join(out, base, new)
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

    # One DOI, two PMIDs: the record stored first keeps its PMID and bibliographic data.
    stored_pmid = str(papers[wanted].get("pmid") or "") if wanted in papers else ""
    if pmid and stored_pmid and pmid != stored_pmid:
        kept = _fill(papers[wanted], {f: v for f, v in record.items()
                                      if f not in SCORE_FIELDS and f not in ("first_seen", "source")})
        papers[wanted] = _with_defaults(kept)
        return wanted, False

    old = {}
    for k in sorted(found, key=lambda k: -_priority(papers[k])):  # stable: `wanted` wins ties
        old = _fill(old, papers[k]) if old else dict(papers[k])
    if found:
        scored = papers[max(found, key=lambda k: _progress(papers[k]))]
        old = {f: v for f, v in old.items() if f not in SCORE_FIELDS}
        old.update({f: v for f, v in scored.items() if f in SCORE_FIELDS})

    merged = _combine(old, record)
    seen = [papers[k]["first_seen"] for k in found if papers[k].get("first_seen")]
    merged["first_seen"] = min(seen) if seen else (today or date.today().isoformat())
    merged.setdefault("status", "pending")
    merged = _with_defaults(merged)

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
    _join(out, first, other)
    return out


def _join(out, a, b):
    """Fields that combine both records: tracks (union) and the true-wins flags."""
    out["tracks"] = sorted(set(a.get("tracks") or []) | set(b.get("tracks") or []))
    for field in TRUE_WINS:
        if a.get(field) or b.get(field):
            out[field] = True


def _with_defaults(paper):
    for field, default in DEFAULTS.items():
        if paper.get(field) is None:
            paper[field] = type(default)()
    return paper


def is_preprint(p):
    return (p.get("source") == "preprint" or "Preprint" in (p.get("types") or [])
            or (p.get("journal") or "").lower() in PREPRINT_SERVERS)


def is_news(p):
    """News and editorials: kept in the list, never scored."""
    return bool(NEWS_TYPES & set(p.get("types") or []) or NEWS_DOI.match(p.get("doi") or ""))


def is_duplicate(p, papers):
    """A preprint whose published version is also stored: skip it when showing lists."""
    return p.get("preprint_of") in papers


def is_featured(p, papers):
    """Completely scored and selected, not retracted and not a duplicate preprint."""
    return p.get("status") == "scored" and p.get("selected") is True and not p.get("retracted") and not is_duplicate(p, papers)


def is_peer_reviewed(p):
    """A research paper or review in a journal. Judged by the kind of source, not by the review record of the paper."""
    return (p.get("kind") in ("original", "review") and not is_preprint(p) and not is_news(p)
            and not NOT_REVIEWED_TYPES & set(p.get("types") or []))


def rank(key, p):
    """Sort key, best first: total score, then new finding, human evidence with experiments, and the newer paper."""
    mean = p["scores"]["mean"]
    return (-p["score_total"], -mean["new_finding"], -mean["human_functional"],
            -int((p.get("first_seen") or "0").replace("-", "")), key)


def _plain(text):
    text = unicodedata.normalize("NFKD", text or "").casefold()
    return "".join(c for c in text if c.isalnum())


def _title_author(p):
    title, authors = _plain(p.get("title")), p.get("authors") or []
    # Very short titles ("Reply", "Editorial") say nothing about identity.
    return (title, _plain(authors[0])) if len(title) >= 25 and authors else None


def link_preprints(papers):
    """Set preprint_of / published_as from stored references, then from title + first author."""
    for p in papers.values():
        p.pop("preprint_of", None)
        p.pop("published_as", None)
    preprints = sorted(k for k, p in papers.items() if is_preprint(p))
    published = sorted(k for k, p in papers.items() if not is_preprint(p))
    by_pmid = {"pmid:" + str(papers[k]["pmid"]): k for k in published if papers[k].get("pmid")}
    by_title, by_ref = {}, {}
    for k in published:
        match = _title_author(papers[k])
        if match:
            by_title.setdefault(match, k)
        ref = normalize_doi(papers[k].get("preprint_ref"))
        if ref:
            by_ref.setdefault(ref, k)
    for k in preprints:
        p = papers[k]
        target = by_pmid.get(p.get("published_ref")) or by_ref.get(k) or by_title.get(_title_author(p))
        if target:
            p["preprint_of"] = target
            papers[target].setdefault("published_as", k)


def mark_retracted_titles(papers):
    for p in papers.values():
        if RETRACTED_TITLE.match(p.get("title") or ""):
            p["retracted"] = True


def expire_unscored(papers, today=None):
    """The only place where fetching changes `status`.

    pending without an abstract 14 days after first_seen becomes unscored;
    if an abstract arrives later, the paper goes back to pending.
    Returns (expired, revived).
    """
    limit = (date.fromisoformat(today) if today else date.today()) - timedelta(days=UNSCORED_AFTER_DAYS)
    expired = revived = 0
    for p in papers.values():
        if (p.get("status") == "pending" and p.get("has_abstract") is False
                and p.get("first_seen") and p["first_seen"] <= limit.isoformat()):
            p["status"], p["no_abstract_expired"] = "unscored", True
            expired += 1
        elif p.get("no_abstract_expired") and p.get("has_abstract"):
            if p.get("status") == "unscored":
                p["status"] = "pending"
                revived += 1
            del p["no_abstract_expired"]
    return expired, revived
