"""Get the text of one paper: open-access full text from Europe PMC, else the abstract.

Abstracts and full text are written to cache/ only (git-ignored, never published).
"""
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import fetch_pubmed
import store

EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
FULLTEXT_TIMEOUT = 40
MIN_BODY_CHARS = 3000  # shorter than this is not a usable full text


def fulltext_dir():
    return store.ABSTRACTS.parent / "fulltext"


def get(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "tme-tracker"})
    with urllib.request.urlopen(request, timeout=timeout) as r:
        return r.read()


# ---- abstracts ----

def _pubmed_abstracts(pmids):
    """{pmid: abstract} from one efetch request."""
    raw = fetch_pubmed.call("efetch.fcgi", {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"})
    found = {}
    for article in ET.fromstring(raw).findall("PubmedArticle"):
        paper, abstract = fetch_pubmed.parse(article)
        found[paper["pmid"]] = abstract
    return found


def _europepmc_abstracts(dois):
    """{doi: abstract} from one search request."""
    query = " OR ".join(f'DOI:"{d}"' for d in dois)
    url = EUROPEPMC + "search?" + urllib.parse.urlencode(
        {"query": query, "resultType": "core", "format": "json", "pageSize": 100})
    found = {}
    for hit in json.loads(get(url, 60))["resultList"]["result"]:
        text = clean_abstract(hit.get("abstractText") or "")
        if text:
            found[store.normalize_doi(hit.get("doi"))] = text
    return found


def clean_abstract(text):
    """Europe PMC abstracts contain HTML tags."""
    text = re.sub(r"</?(h\d|p|sec|br)\b[^>]*>", " ", text)
    return " ".join(re.sub(r"</?[a-zA-Z][^>]*>", "", text).split())


def fill_abstracts(keys, papers, log=print):
    """Return the abstract cache after fetching, in batches, what it lacks for `keys`.

    A failed source is reported and skipped; the papers are tried again next run.
    """
    cache = store.load_abstracts()
    missing = [k for k in keys if not cache.get(k)]
    by_pmid = {str(papers[k]["pmid"]): k for k in missing if papers[k].get("pmid")}
    by_doi = {papers[k]["doi"].lower(): k for k in missing
              if not papers[k].get("pmid") and papers[k].get("doi") and '"' not in papers[k]["doi"]}
    added = 0
    for ids, size, fetch in ((by_pmid, 200, _pubmed_abstracts), (by_doi, 25, _europepmc_abstracts)):
        names = list(ids)
        for i in range(0, len(names), size):
            try:
                found = fetch(names[i:i + size])
            except (OSError, ValueError, KeyError, ET.ParseError, http.client.HTTPException) as e:
                log(f"abstract lookup failed ({type(e).__name__}); will retry next run")
                continue
            for name, text in found.items():
                if text and name in ids:
                    cache[ids[name]] = text
                    added += 1
    if added:
        store.save_abstracts(cache)
    return cache


# ---- full text ----

SKIP_TAGS = {"ref-list", "contrib-group", "aff", "author-notes", "table", "tex-math", "object-id",
             "fn-group", "ack", "glossary", "permissions", "label"}
BLOCK_TAGS = {"p", "title", "list-item", "caption", "sec", "disp-quote", "def-item"}
DROP_TITLES = re.compile(r"competing|conflicts? of interest|declaration of (competing )?interest|disclosure|"
                         r"author(s'|s|'s)? contribution|credit author|funding|acknowledg|affiliation", re.I)
DATA_TITLES = re.compile(r"(data|code|materials?|software)\b[^.]{0,60}\bavailab|availability of|"
                         r"accession (number|code)|deposited data", re.I)
# Some Europe PMC files have no <back>: these are sections inside <body>.
DROP_SECTIONS = re.compile(r"^(references|bibliography|footnotes|associated data|contributor information|"
                           r"declarations|ethic|(electronic )?supplement|abbreviations)", re.I)
DROP_TYPES = re.compile(r"COI|conflict|contrib|funding|ref-list|associated-data|fn-group|supplementary", re.I)
# Which blocks survive truncation, most important first.
PRIORITY = ("abstract", "data", "results", "methods", "intro", "discussion", "other")


def _text(node):
    """Plain text of an element, one line per block, without reference markers."""
    if node.tag in SKIP_TAGS or (node.tag == "xref" and node.get("ref-type") == "bibr"):
        return ""
    parts = [node.text or ""]
    for child in node:
        parts += [_text(child), child.tail or ""]
    out = "".join(parts)
    return f"\n{out}\n" if node.tag in BLOCK_TAGS else out


def _tidy(text):
    lines = (" ".join(line.split()) for line in text.split("\n"))
    # Removing citation markers leaves empty brackets behind.
    return "\n".join(re.sub(r"\s*[\[(][\s,;–-]*[\])]", "", line) for line in lines if line)


def _title(node):
    title = node.find("title")
    return " ".join("".join(title.itertext()).split()) if title is not None else ""


def _types(node):
    return " ".join(filter(None, (node.get("sec-type"), node.get("notes-type"), node.get("fn-type"))))


def _is_data(node):
    if "data-availability" in _types(node) or DATA_TITLES.search(_title(node)):
        return True
    # Footnotes have no title; the statement names itself at the start.
    return node.tag == "fn" and bool(DATA_TITLES.search("".join(node.itertext()).strip()[:60]))


def _is_dropped(node):
    title = _title(node)
    return bool(DROP_TITLES.search(title) or DROP_SECTIONS.search(title) or DROP_TYPES.search(_types(node)))


def _prune(node, data):
    """Remove unwanted sections at any depth and move data availability statements to `data`."""
    for child in list(node):
        section = child.tag in ("sec", "notes", "fn")
        if section and _is_data(child):
            data.append(_tidy(_text(child)))
            node.remove(child)
        else:
            _prune(child, data)  # first, so that statements inside a dropped section are kept
            if section and _is_dropped(child):
                node.remove(child)


def _kind(sec):
    name = f"{sec.get('sec-type') or ''} {_title(sec)}".lower()
    if "supplement" in name:
        return "other"
    for kind, pattern in (("methods", r"method|materials|experimental (procedures|model)|star"),
                          ("results", r"result|finding"), ("discussion", r"discussion|conclusion|limitation"),
                          ("intro", r"intro|background")):
        if re.search(pattern, name):
            return kind
    return "results"  # many journals use topic headings for result sections


def parse_fulltext(xml, max_chars, fallback_abstract=""):
    """JATS XML to plain text with headings, or None when there is no usable body."""
    root = ET.fromstring(xml)
    data = []
    # Data statements can sit in article-meta, body or back.
    for custom in root.findall("front/article-meta/custom-meta-group/custom-meta"):
        value = " ".join("".join(custom.itertext()).split())
        if DATA_TITLES.search(value):
            data.append(value)
    body, back = root.find("body"), root.find("back")
    for part in (body, back):
        if part is not None:
            _prune(part, data)
    if body is None:
        return None

    abstract = next((a for a in root.findall("front/article-meta/abstract")
                     if a.get("abstract-type") in (None, "", "summary")), None)
    abstract = _tidy(_text(abstract)) if abstract is not None else clean_abstract(fallback_abstract)

    blocks, loose = [], []  # (kind, text) in document order
    for child in body:
        if child.tag == "sec":
            blocks.append((_kind(child), _tidy(_text(child))))
        else:
            loose.append(_text(child))
    if loose:  # paragraphs outside any section: usually the introduction
        blocks.insert(0, ("intro" if blocks else "results", _tidy("".join(loose))))
    blocks = [b for b in blocks if b[1]]
    if sum(len(t) for _, t in blocks) < MIN_BODY_CHARS:
        return None

    blocks = ([("abstract", abstract)] if abstract else []) + blocks
    blocks += [("data", t) for t in dict.fromkeys(data) if t]
    headed = {"abstract": "## Abstract\n", "data": "## Data availability\n"}
    blocks = [(k, headed.get(k, "## ") + t) for k, t in blocks]

    kept, room = {}, max_chars
    for i in sorted(range(len(blocks)), key=lambda i: PRIORITY.index(blocks[i][0])):
        text = blocks[i][1][:max(room, 0)]
        if len(text) > 200 or text == blocks[i][1]:
            kept[i] = text
            room -= len(text) + 2
    return "\n\n".join(kept[i] for i in sorted(kept))


def fetch_xml(pmcid):
    """The cached or downloaded XML, or None. At most one retry."""
    if not re.fullmatch(r"PMC\d+", pmcid or ""):
        return None
    path = fulltext_dir() / f"{pmcid}.xml"
    if path.exists():
        return path.read_bytes()
    for attempt in range(2):
        try:
            raw = get(f"{EUROPEPMC}{pmcid}/fullTextXML", FULLTEXT_TIMEOUT)
            ET.fromstring(raw)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
        except (OSError, ET.ParseError, http.client.HTTPException):
            pass
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(raw)
            tmp.replace(path)
            return raw
        if attempt == 0:
            time.sleep(2)
    return None


def prepare(key, paper, abstracts, max_chars):
    """(text, basis) with basis "fulltext" or "abstract". The text is "" when there is nothing."""
    abstract = abstracts.get(key) or ""
    xml = fetch_xml(paper.get("pmcid"))
    if xml:
        try:
            text = parse_fulltext(xml, max_chars, abstract)
        except ET.ParseError:
            text = None
        if text:
            return text, "fulltext"
    return abstract, "abstract"
