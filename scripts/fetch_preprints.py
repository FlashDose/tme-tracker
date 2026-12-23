"""bioRxiv and medRxiv preprints through Europe PMC (rest/search).

Looks back by the date Europe PMC indexed the record (FIRST_IDATE). Stored preprints are
also looked up again by DOI, because Europe PMC adds the published version and
withdrawals to old records. Versions of one preprint share a DOI and are one record.
Run through scripts/fetch.py.
"""
import html
import http.client
import json
import re
import time
import urllib.parse
import urllib.request

import store

API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
SERVERS = {"biorxiv": "bioRxiv", "medrxiv": "medRxiv"}
USER_AGENT = "tme-tracker"  # generic on purpose: no personal contact details


def get_json(url, params, timeout=60, attempts=4):
    """GET and parse JSON, retrying on network errors and cut-off replies."""
    request = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": USER_AGENT})
    for attempt in range(attempts):
        try:
            time.sleep(0.3)
            with urllib.request.urlopen(request, timeout=timeout) as r:
                return json.loads(r.read())
        except (OSError, http.client.HTTPException, ValueError):
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)


def clean(value):
    """Text without HTML/JATS tags."""
    value = re.sub(r"</?(?:jats:)?(?:i|b|em|strong|sub|sup|sc|italic|bold|span)\b[^<>]*>", "", value or "")
    value = re.sub(r"</?[A-Za-z][^<>]*>", " ", value)
    return " ".join(html.unescape(value).split())


def epmc_any(terms):
    """OR of title/abstract phrases in Europe PMC syntax.

    A wildcard works on a single word only; inside quotes Europe PMC ignores it,
    so a phrase ending in * is searched as singular and plural.
    """
    parts = []
    for term in terms:
        if term.endswith("*") and " " not in term:
            parts.append(f"TITLE_ABS:{term}")
        elif term.endswith("*"):
            parts += [f'TITLE_ABS:"{term[:-1]}"', f'TITLE_ABS:"{term[:-1]}s"']
        else:
            parts.append(f'TITLE_ABS:"{term}"')
    return " OR ".join(parts)


def build_query(cfg, track, start, end):
    publishers = " OR ".join(f'PUBLISHER:"{name}"' for name in SERVERS.values())
    groups = [cfg["tme_terms"], *cfg["tracks"][track]["groups"]]
    return (f"SRC:PPR AND ({publishers}) AND FIRST_IDATE:[{start.isoformat()} TO {end.isoformat()}] AND "
            + " AND ".join(f"({epmc_any(g)})" for g in groups))


def search(query):
    """All results of a query, following cursorMark."""
    results, cursor = [], "*"
    while True:
        data = get_json(API, {"query": query, "format": "json", "resultType": "core",
                              "pageSize": 100, "cursorMark": cursor})
        if "hitCount" not in data or "resultList" not in data:
            raise RuntimeError(f"Europe PMC search failed: {str(data)[:200]}")
        page = data["resultList"]["result"]
        results += page
        following = data.get("nextCursorMark")
        if not page or not following or following == cursor or len(results) >= data["hitCount"]:
            break
        cursor = following
    missing = data["hitCount"] - len(results)
    if missing > 2 and missing > 0.05 * data["hitCount"]:
        raise RuntimeError(f"Europe PMC returned {len(results)} of {data['hitCount']} results")
    return results


def parse(result):
    """Return (paper, abstract), or None for a record without a DOI or a known server."""
    server = SERVERS.get(((result.get("bookOrReportDetails") or {}).get("publisher") or "").lower())
    doi = store.normalize_doi(result.get("doi"))
    if not server or not doi:
        return None
    authors = [a.get("lastName") or a.get("collectiveName") or a.get("fullName")
               for a in (result.get("authorList") or {}).get("author", [])]
    abstract = clean(result.get("abstractText"))
    paper = {"pmid": "", "doi": doi, "pmcid": result.get("pmcid") or "", "title": clean(result.get("title")),
             "journal": server, "authors": [a for a in authors if a], "types": ["Preprint"],
             "entered": result.get("firstIndexDate") or "", "tracks": [], "source": "preprint",
             "has_abstract": bool(abstract)}
    for note in (result.get("commentCorrectionList") or {}).get("commentCorrection", []):
        if note.get("type") == "Preprint of" and note.get("source") == "MED" and note.get("id"):
            paper["published_ref"] = "pmid:" + note["id"]
    kinds = [k.lower() for k in (result.get("pubTypeList") or {}).get("pubType", [])]
    if "preprint-withdrawal" in kinds or store.RETRACTED_TITLE.match(paper["title"]):
        paper["retracted"] = True
    return paper, abstract


def add(papers, abstracts, paper, abstract):
    key, is_new = store.merge(papers, paper, abstracts=abstracts)
    if papers[key]["source"] == "preprint" and abstract or key not in abstracts:
        abstracts[key] = abstract
    return is_new


def fetch(cfg, start, end, papers, abstracts):
    found = {}
    for track in cfg["tracks"]:
        for result in search(build_query(cfg, track, start, end)):
            record = parse(result)
            if record:
                paper, abstract = found.setdefault(record[0]["doi"], record)
                paper["tracks"] = sorted(set(paper["tracks"]) | {track})
    new = sum(add(papers, abstracts, paper, abstract) for paper, abstract in found.values())

    old = sorted(k for k, p in papers.items() if p.get("source") == "preprint" and k not in found)
    for i in range(0, len(old), 25):
        dois = " OR ".join(f'DOI:"{doi}"' for doi in old[i:i + 25])
        for result in search(f"SRC:PPR AND ({dois})"):
            record = parse(result)
            if record and record[0]["doi"] in papers:
                record[0]["entered"] = ""  # keep the date it was first indexed
                add(papers, abstracts, *record)
    return {"count": len(found), "new": new}
