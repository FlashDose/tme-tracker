"""Keep the graphical abstracts of selected papers in data/images/.

Usage: python scripts/images.py

Run every day after scoring. A picture is taken only from the open data of PubMed Central, only
when the paper marks it as its graphical abstract, and only under a Creative Commons licence. The
file is stored unchanged (some licences forbid changes) and shown with its licence and source.
Ordinary figures are never used. PMC often gets a paper days or weeks after PubMed, so papers
without an answer are asked about again until they are KEEP_ASKING days old.

data/images.json: {paper key: {"file", "license", "license_url", "source"}} for a picture and
{"none": reason} when there certainly is none.
"""
import http.client
import json
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import material
import store

BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"
S3 = "{http://s3.amazonaws.com/doc/2006-03-01/}"
HREF = "{http://www.w3.org/1999/xlink}href"
LICENSES = {"CC BY": "by", "CC BY-SA": "by-sa", "CC BY-ND": "by-nd", "CC BY-NC": "by-nc",
            "CC BY-NC-SA": "by-nc-sa", "CC BY-NC-ND": "by-nc-nd"}
GRAPHICAL = re.compile(r"\s*(image, )?(graphic(al)?|visual) abstract\b", re.I)
KEEP_ASKING = 60  # days
MAX_BYTES = 3_000_000
TIMEOUT = 30
FAILURES = (OSError, ET.ParseError, http.client.HTTPException, ValueError, KeyError)


def index_path():
    return store.PAPERS.with_name("images.json")


def folder():
    return store.PAPERS.with_name("images")


def kind_of(data):
    """File ending of a picture, by its first bytes; None for anything else."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    return "png" if data[:8] == b"\x89PNG\r\n\x1a\n" else None


def text_of(node):
    return "".join(node.itertext()) if node is not None else ""


def graphical_abstract(root):
    """File name of the picture that the paper itself marks as its graphical abstract, or None."""
    marked = root.findall("front/article-meta/abstract")
    marked.sort(key=lambda a: a.get("abstract-type") != "graphical")  # that one first
    marked += [s for s in root.iter("sec") if GRAPHICAL.match(text_of(s.find("title")))]
    marked += [f for f in root.iter("fig")
               if any(GRAPHICAL.match(text_of(f.find(tag))) for tag in ("label", "caption", "alt-text"))]
    for node in marked:
        for graphic in node.iter("graphic"):
            if graphic.get(HREF):
                return graphic.get(HREF)
    return None


def license_url(root, code):
    """The licence address given in the paper, else version 4.0 of the licence named by PMC."""
    name = LICENSES[code]
    permissions = root.find("front/article-meta/permissions")
    for node in permissions.iter() if permissions is not None else ():
        for value in (*node.attrib.values(), node.text or ""):
            found = re.search(rf"creativecommons\.org/licenses/{name}/(\d\.\d)", value)
            if found:
                return f"https://creativecommons.org/licenses/{name}/{found.group(1)}/"
    return f"https://creativecommons.org/licenses/{name}/4.0/"


def latest_files(pmcid):
    """Names of the files of the newest version of a paper: {file name: key in the bucket}."""
    listing = ET.fromstring(material.get(BUCKET + "?" + urlencode({"list-type": 2, "prefix": pmcid + "."}), TIMEOUT))
    keys = [c.findtext(S3 + "Key") for c in listing.iter(S3 + "Contents")]
    found = [(int(m.group(1)), m.group(2), k) for k in keys
             if (m := re.fullmatch(re.escape(pmcid) + r"\.(\d+)/([^/]+)", k))]
    newest = max((v for v, _, _ in found), default=0)
    return {name: key for v, name, key in found if v == newest}


def look_up(paper):
    """(record, picture) for one paper; (None, None) when PMC does not have it yet."""
    pmcid = paper["pmcid"]
    files = latest_files(pmcid)
    meta = next((k for n, k in files.items() if re.fullmatch(pmcid + r"\.\d+\.json", n)), None)
    text = next((k for n, k in files.items() if re.fullmatch(pmcid + r"\.\d+\.xml", n)), None)
    if not meta or not text:
        return None, None
    code = json.loads(material.get(BUCKET + quote(meta), TIMEOUT)).get("license_code")
    if code not in LICENSES:
        return {"none": "licence"}, None
    root = ET.fromstring(material.get(BUCKET + quote(text), TIMEOUT))
    name = graphical_abstract(root)
    if not name:
        return {"none": "no graphical abstract"}, None
    if name not in files:
        return None, None
    picture = material.get(BUCKET + quote(files[name]), TIMEOUT)
    kind = kind_of(picture)
    if not kind or len(picture) > MAX_BYTES:
        return {"none": "unusable file"}, None
    return {"file": f"{pmcid}.{kind}", "license": code, "license_url": license_url(root, code), "source": pmcid}, picture


def wanted(papers, index, today):
    since = (today - timedelta(days=KEEP_ASKING)).isoformat()
    return sorted(k for k, p in papers.items()
                  if store.is_featured(p, papers) and k not in index and p.get("first_seen", "") >= since
                  and re.fullmatch(r"PMC\d+", p.get("pmcid") or ""))


def main(today=None, log=print):
    papers, index = store.load_papers(), store.load_json(index_path(), {})
    keys = wanted(papers, index, today or datetime.now(timezone.utc).date())

    def one(key):
        try:
            return look_up(papers[key])
        except FAILURES as e:
            return type(e).__name__, None
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(one, keys))
    failed = new = 0
    for key, (record, picture) in zip(keys, answers):
        if isinstance(record, str):
            failed += 1
            log(f"{key}: {record}; will be tried again")
        elif record:
            if picture:
                folder().mkdir(parents=True, exist_ok=True)
                (folder() / record["file"]).write_bytes(picture)
                new += 1
            index[key] = record
    if any(isinstance(r, dict) for r, _ in answers):
        store.save_json(index_path(), index)
    log(f"graphical abstracts: asked about {len(keys)} papers, {new} new pictures, {failed} failed, "
        f"{sum('file' in r for r in index.values())} in all")
    return 1 if keys and failed == len(keys) else 0


if __name__ == "__main__":
    sys.exit(main())
