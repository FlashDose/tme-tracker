"""Fetch new TME papers from PubMed into data/papers.json.

Usage: python scripts/fetch_pubmed.py [--days 7]

Searches by *entry date* (when PubMed added the record), not publication date,
and looks back several days on every run, so late records are not missed.
Records are keyed by DOI (or "pmid:<id>" when there is none), so the same paper
from another source can be merged later. Stored records are updated, never duplicated.
Abstracts go to cache/ (git-ignored): they are never published.
scripts/fetch.py runs this together with the other sources.
"""
import argparse, http.client, json, os, re, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import store

API = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"


def call(endpoint, params):
    """POST to NCBI, retrying on failure. Without an API key NCBI allows 3 requests/second."""
    params = {**params, "tool": "tme-tracker"}
    if os.environ.get("NCBI_API_KEY"):
        params["api_key"] = os.environ["NCBI_API_KEY"]
    body = urllib.parse.urlencode(params).encode()
    for attempt in range(5):
        try:
            time.sleep(0.4)
            with urllib.request.urlopen(API + endpoint, body, timeout=60) as r:
                return r.read()
        except (OSError, http.client.HTTPException):  # URLError, timeouts, resets, cut-off replies
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def pubmed_any(terms):
    """OR of title/abstract phrases. A trailing * is PubMed truncation."""
    return " OR ".join(f'"{t}"[tiab]' for t in terms)


def build_query(cfg, track):
    """TME terms AND every group of the track; terms inside a group are alternatives."""
    groups = [cfg["tme_terms"], *cfg["tracks"][track]["groups"]]
    return " AND ".join(f"({pubmed_any(g)})" for g in groups)


def _words(text):
    return re.sub(r"[\s\-\u2010-\u2015]+", " ", text.lower())


def matches(terms, text):
    """Local version of the search: any term occurs as whole words (* = any word ending)."""
    text = _words(text)
    return any(re.search(r"(?<![^\W_])" + re.escape(_words(t)).replace(r"\*", r"[^\W_]*") + r"(?![^\W_])", text)
               for t in terms)


def match_tracks(cfg, text):
    """Tracks whose groups all occur in `text` (used where no search engine decides the track)."""
    return sorted(name for name, track in cfg["tracks"].items()
                  if all(matches(group, text) for group in track["groups"]))


def search(query, start, end):
    raw = call("esearch.fcgi", {
        "db": "pubmed", "term": query, "retmode": "json", "retmax": 9999,
        "datetype": "edat", "mindate": start.strftime("%Y/%m/%d"), "maxdate": end.strftime("%Y/%m/%d")})
    result = json.loads(raw)["esearchresult"]
    if "ERROR" in result or "count" not in result:
        raise RuntimeError(f"PubMed search failed: {result}")
    ids = result["idlist"]
    if len(ids) != int(result["count"]):
        raise RuntimeError(f"PubMed returned {len(ids)} of {result['count']} ids; use a shorter date range")
    return ids


def text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def parse(article):
    cit, info = article.find("MedlineCitation"), article.find("PubmedData")
    art = cit.find("Article")
    ids = {i.get("IdType"): text(i) for i in info.findall("ArticleIdList/ArticleId")}
    entered = next((d for d in info.findall("History/PubMedPubDate") if d.get("PubStatus") == "entrez"), None)
    entered = date(*(int(text(entered.find(p))) for p in ("Year", "Month", "Day"))).isoformat() if entered is not None else ""
    authors = [text(a.find("LastName")) or text(a.find("CollectiveName")) for a in art.findall("AuthorList/Author")]
    parts = []
    for p in art.findall("Abstract/AbstractText"):
        parts.append((p.get("Label") + ": " if p.get("Label") else "") + text(p))
    return {
        "pmid": text(cit.find("PMID")),
        "doi": ids.get("doi", "").lower(),
        "pmcid": ids.get("pmc", ""),
        "title": text(art.find("ArticleTitle")),
        "journal": text(art.find("Journal/ISOAbbreviation")) or text(art.find("Journal/Title")),
        "authors": [a for a in authors if a],
        "types": [text(t) for t in art.findall("PublicationTypeList/PublicationType")],
        "entered": entered,
    }, "\n".join(parts)


def efetch(pmids):
    """Return [(paper, abstract)] for the PMIDs; fail on an error reply or too many missing."""
    records = []
    for i in range(0, len(pmids), 200):
        root = ET.fromstring(call("efetch.fcgi", {"db": "pubmed", "id": ",".join(pmids[i:i + 200]), "retmode": "xml"}))
        error = root if root.tag == "ERROR" else root.find(".//ERROR")
        if root.tag != "PubmedArticleSet" or error is not None:
            raise RuntimeError(f"PubMed efetch failed: {root.tag} {text(error)[:100]}")
        records += [parse(article) for article in root.findall("PubmedArticle")]
    missing = set(pmids) - {paper["pmid"] for paper, _ in records}
    if len(missing) > 2 and len(missing) > 0.05 * len(pmids):
        raise RuntimeError(f"PubMed efetch returned only {len(pmids) - len(missing)} of {len(pmids)} records")
    return records


def add(papers, abstracts, paper, abstract, tracks=()):
    """Merge one PubMed record and cache its abstract. Return (key, is_new)."""
    paper = dict(paper, tracks=list(tracks), source="pubmed", has_abstract=bool(abstract))
    key, is_new = store.merge(papers, paper, abstracts=abstracts)
    # A second PMID with the same DOI must not replace the abstract of the first one.
    if papers[key]["pmid"] == paper["pmid"] and (abstract or key not in abstracts):
        abstracts[key] = abstract  # never replace an abstract with nothing
    return key, is_new


def fetch(cfg, start, end, papers, abstracts):
    """Search each track by entry date and merge the results into `papers`."""
    tracks, per_track = {}, {}
    for name in cfg["tracks"]:
        found = search(build_query(cfg, name), start, end)
        per_track[name] = len(found)
        for pmid in found:
            tracks.setdefault(pmid, []).append(name)
    new, parsed = 0, set()
    for paper, abstract in efetch(list(tracks)):
        new += add(papers, abstracts, paper, abstract, tracks.get(paper["pmid"], []))[1]
        parsed.add(paper["pmid"])
    return {"count": len(tracks), "new": new, "per_track": per_track,
            "missing": [p for p in tracks if p not in parsed]}


def esearch_ids(term):
    """All PMIDs matching `term`, without a date limit."""
    result = json.loads(call("esearch.fcgi", {"db": "pubmed", "term": term, "retmode": "json", "retmax": 9999}))
    result = result["esearchresult"]
    if "ERROR" in result or "idlist" not in result:
        raise RuntimeError(f"PubMed search failed: {str(result)[:200]}")
    return result["idlist"]


def complete_recent(papers, abstracts, today, days=30):
    """Fetch recent PubMed records again while the abstract or PMCID is still missing."""
    since = (today - timedelta(days=days)).isoformat()
    pmids = sorted(p["pmid"] for p in papers.values()
                   if p.get("source") == "pubmed" and p.get("pmid") and p.get("first_seen", "") >= since
                   and not (p.get("has_abstract") and p.get("pmcid")))
    for paper, abstract in efetch(pmids):
        add(papers, abstracts, paper, abstract)
    return len(pmids)


def lookup_dois(cfg, papers, abstracts):
    """Find Crossref-only records in PubMed by DOI and upgrade them. Return how many."""
    dois = sorted(k for k, p in papers.items()
                  if p.get("source") == "crossref" and not p.get("pmid") and p.get("doi"))
    pmids = []
    for i in range(0, len(dois), 50):
        pmids += esearch_ids(" OR ".join(f'"{doi}"[aid]' for doi in dois[i:i + 50]))
    wanted, upgraded = set(dois), 0
    for paper, abstract in efetch(sorted(set(pmids))):
        doi = store.normalize_doi(paper["doi"])
        if doi not in wanted:  # only exact DOI matches
            continue
        tracks = match_tracks(cfg, f"{paper['title']}\n{abstract}")
        add(papers, abstracts, paper, abstract, tracks)
        upgraded += 1
    return upgraded


def mark_retracted(papers):
    """Ask PubMed which of the stored PMIDs are now retracted publications."""
    by_pmid = {p["pmid"]: p for p in papers.values() if p.get("pmid")}
    pmids, found = sorted(by_pmid), 0
    for i in range(0, len(pmids), 200):
        uids = " OR ".join(f"{pmid}[uid]" for pmid in pmids[i:i + 200])
        for pmid in esearch_ids(f'"Retracted Publication"[pt] AND ({uids})'):
            if pmid in by_pmid:
                by_pmid[pmid]["retracted"] = True
                found += 1
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="how many days to look back")
    days = ap.parse_args().days
    try:
        with store.exclusive():  # or a scoring run that is saving its results would be overwritten
            run(days)
    except store.Busy as e:
        raise SystemExit(str(e))


def run(days):
    end = date.today() + timedelta(days=1)  # PubMed may already be on tomorrow's date
    start = date.today() - timedelta(days=days)
    cfg = store.load_json(store.ROOT / "config" / "queries.json", None)
    papers, abstracts = store.load_papers(), store.load_abstracts()
    result = fetch(cfg, start, end, papers, abstracts)
    store.save_papers(papers)
    store.save_abstracts(abstracts)
    for name, count in result["per_track"].items():
        print(f"{name}: {count} records")
    print(f"unique {result['count']}, new {result['new']}, total {len(papers)}, "
          f"not parsed {len(result['missing'])} {result['missing'][:5]}")


if __name__ == "__main__":
    main()
