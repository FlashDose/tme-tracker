"""Build docs/index.html from data/papers.json. Usage: python scripts/build_site.py"""
import json
from datetime import date
from html import escape
from itertools import groupby
from pathlib import Path
from string import Template

ROOT = Path(__file__).resolve().parent.parent
MAX_DAYS = 30  # how many dates to show on the front page
HIDDEN_TYPES = {"Published Erratum", "Retraction Notice", "Retraction of Publication", "Comment"}
REVIEW_TYPES = {"Review", "Systematic Review", "Meta-Analysis"}

cfg = json.loads((ROOT / "config/queries.json").read_text("utf-8"))
papers = json.loads((ROOT / "data/papers.json").read_text("utf-8")).values()
labels = {k: v["label"] for k, v in cfg["tracks"].items()}


def card(p):
    link = f"https://doi.org/{p['doi']}" if p["doi"] else f"https://pubmed.ncbi.nlm.nih.gov/{p['pmid']}/"
    who = p["authors"][0] + (f" … {p['authors'][-1]}" if len(p["authors"]) > 1 else "") if p["authors"] else ""
    review = bool(REVIEW_TYPES & set(p["types"]))
    tags = [f'<span class="{t}">{escape(labels[t])}</span>' for t in p["tracks"]]
    tags += ["<span>Review</span>"] if review else []
    tags += [f'<a href="https://pmc.ncbi.nlm.nih.gov/articles/{escape(p["pmcid"])}/">Free full text</a>'] if p["pmcid"] else []
    return (f'<article data-t="{" ".join(p["tracks"])}"{" data-r=1" if review else ""}>'
            f'<h3><a href="{escape(link)}">{escape(p["title"])}</a></h3>'
            f'<div class="soft">{escape(" · ".join(x for x in (p["journal"], who) if x))}</div>'
            f'<div class="tags">{"".join(tags)}</div></article>')


shown = [p for p in papers if not HIDDEN_TYPES & set(p["types"])]
shown.sort(key=lambda p: (p["entered"], p["pmid"]), reverse=True)
days = [(d, list(g)) for d, g in groupby(shown, key=lambda p: p["entered"])][:MAX_DAYS]
body = "\n".join(f'<section><h2>{d}</h2>{"".join(map(card, g))}</section>' for d, g in days)
buttons = '<button data-track="" aria-pressed="true">All</button>' + "".join(
    f'<button data-track="{k}" aria-pressed="false">{escape(v)}</button>' for k, v in labels.items())

html = Template((ROOT / "scripts/template.html").read_text("utf-8")).substitute(
    updated=date.today().isoformat(), buttons=buttons, body=body)
(ROOT / "docs").mkdir(exist_ok=True)
(ROOT / "docs/index.html").write_text(html, "utf-8")
print(f"built docs/index.html with {sum(len(g) for _, g in days)} papers")
