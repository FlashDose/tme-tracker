"""Fetch new TME papers from PubMed into data/papers.json.

Usage: python scripts/fetch_pubmed.py [--days 7]

Searches by *entry date* (when PubMed added the record), not publication date,
and looks back several days on every run, so late records are not missed.
Records are keyed by DOI (or "pmid:<id>" when there is none), so the same paper
from another source can be merged later. Stored records are updated, never duplicated.
Abstracts go to cache/ (git-ignored): they are never published.
"""
import argparse, json, os, time, urllib.error, urllib.parse, urllib.request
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
        except (urllib.error.URLError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def build_query(cfg, track):
    terms = " OR ".join(f'"{t}"[tiab]' for t in cfg["tme_terms"])
    return f"({terms}) AND ({cfg['tracks'][track]['extra']})"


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="how many days to look back")
    days = ap.parse_args().days
    end = date.today() + timedelta(days=1)  # PubMed may already be on tomorrow's date
    start = date.today() - timedelta(days=days)
    cfg = store.load_json(store.ROOT / "config" / "queries.json", None)

    tracks = {}
    for name in cfg["tracks"]:
        found = search(build_query(cfg, name), start, end)
        print(f"{name}: {len(found)} records")
        for pmid in found:
            tracks.setdefault(pmid, []).append(name)

    papers, abstracts = store.load_papers(), store.load_abstracts()
    new, pmids, parsed = 0, list(tracks), set()
    for i in range(0, len(pmids), 200):
        root = ET.fromstring(call("efetch.fcgi", {"db": "pubmed", "id": ",".join(pmids[i:i + 200]), "retmode": "xml"}))
        for article in root.findall("PubmedArticle"):
            paper, abstract = parse(article)
            paper["tracks"], paper["source"] = tracks[paper["pmid"]], "pubmed"
            key, is_new = store.merge(papers, paper, abstracts=abstracts)
            if abstract or key not in abstracts:  # never replace an abstract with nothing
                abstracts[key] = abstract
            new += is_new
            parsed.add(paper["pmid"])
    missing = [p for p in pmids if p not in parsed]
    store.save_papers(papers)
    store.save_abstracts(abstracts)
    print(f"unique {len(pmids)}, new {new}, total {len(papers)}, not parsed {len(missing)} {missing[:5]}")


if __name__ == "__main__":
    main()
