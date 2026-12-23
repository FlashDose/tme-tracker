"""Newly registered articles of selected journals through Crossref.

These records often have no abstract, so they are picked by their title
(config "crossref_title_terms"). PubMed fills in the rest later (by DOI).
No e-mail address is sent. Run through scripts/fetch.py.
"""
import re

import fetch_pubmed
import store
from fetch_preprints import clean, get_json

API = "https://api.crossref.org/journals/{}/works"
ROWS = 200
FIELDS = "DOI,title,author,abstract,created,relation,update-to"
NEWS_DOI = "10.1038/d41586-"  # Nature news, comment and careers pieces
NOTICE_TITLE = re.compile(
    r"^\W*(?:(?:author|publisher)(?:'s)? correction|correction(?: to| for)?\s*(?::|$)|correction (?:to|for)\b|"
    r"corrigendum|erratum|addendum|retraction(?: note| notice)?\s*(?::|$)|retraction (?:note|notice)|"
    r"(?:editorial )?expression of concern|editor(?:'s|ial) note|editorial\s*(?::|$)|"
    r"(?:reply|response) to\b|reply\s*:|comment on\b|news\s*:|daily briefing|in this issue|"
    r"issue highlights|highlights from)", re.I)
NOTICE_UPDATES = {"correction", "corrigendum", "erratum", "retraction", "withdrawal", "removal",
                  "expression_of_concern", "addendum", "clarification"}


def works(issn, start):
    """All journal articles of one ISSN registered since `start`."""
    items, cursor = [], "*"
    while True:
        data = get_json(API.format(issn), {
            "filter": f"from-created-date:{start.isoformat()},type:journal-article",
            "rows": ROWS, "cursor": cursor, "select": FIELDS}, timeout=150)
        if data.get("status") != "ok":
            raise RuntimeError(f"Crossref failed for {issn}: {str(data)[:200]}")
        message = data["message"]
        items += message["items"]
        cursor = message.get("next-cursor")
        if len(message["items"]) < ROWS or not cursor:
            missing = message.get("total-results", 0) - len(items)
            if missing > 2 and missing > 0.05 * message["total-results"]:
                raise RuntimeError(f"Crossref returned {len(items)} of {message['total-results']} works for {issn}")
            return items


def title_of(item):
    raw = (item.get("title") or [""])[0]
    # Crossref puts line breaks around <sub>/<sup>: "CO\n <sub>2</sub>\n /x" is "CO2/x".
    raw = re.sub(r"\s*\n\s*(?=<su[bp]>)", "", raw)
    raw = re.sub(r"(</su[bp]>)\s*\n\s*(?=[^\w\s])", r"\1", raw)
    return clean(raw)


def notice(item, doi):
    """Return (is_notice, DOIs it retracts)."""
    is_notice, retracted = False, []
    for update in item.get("update-to") or []:
        kind = (update.get("type") or "").lower()
        target = store.normalize_doi(update.get("DOI"))
        if kind in ("retraction", "withdrawal", "removal") and target:
            retracted.append(target)
        is_notice |= kind in NOTICE_UPDATES and target != doi
    return is_notice, retracted


def parse(item, journal):
    """Return (paper, abstract) without tracks."""
    created = (item.get("created") or {}).get("date-time", "")[:10]
    authors = [a.get("family") or a.get("name") for a in item.get("author") or []]
    abstract = re.sub(r"^(Abstract|Summary)\s+", "", clean(item.get("abstract")))
    paper = {"pmid": "", "doi": store.normalize_doi(item.get("DOI")), "pmcid": "", "title": title_of(item),
             "journal": journal, "authors": [a for a in authors if a], "types": [], "entered": created,
             "tracks": [], "source": "crossref", "has_abstract": bool(abstract)}
    for relation in (item.get("relation") or {}).get("has-preprint", []):
        if relation.get("id-type") == "doi":
            paper["preprint_ref"] = store.normalize_doi(relation.get("id"))
    return paper, abstract


def fetch(cfg, start, end, papers, abstracts):
    """`end` is unused: Crossref returns everything registered since `start`."""
    count = new = 0
    retracted = []
    for journal in cfg["crossref_journals"]:
        for item in works(journal["issn"], start):
            paper, abstract = parse(item, journal["name"])
            doi, title = paper["doi"], paper["title"]
            is_notice, targets = notice(item, doi)
            retracted += targets
            if (not doi or not title or doi.startswith(NEWS_DOI) or is_notice or NOTICE_TITLE.match(title)
                    or not fetch_pubmed.matches(cfg["crossref_title_terms"], title)):
                continue
            paper["tracks"] = fetch_pubmed.match_tracks(cfg, f"{title}\n{abstract}")
            key, is_new = store.merge(papers, paper, abstracts=abstracts)
            if abstract and not abstracts.get(key):
                abstracts[key] = abstract
            count += 1
            new += is_new
    for doi in retracted:
        if doi in papers:
            papers[doi]["retracted"] = True
    return {"count": count, "new": new}
