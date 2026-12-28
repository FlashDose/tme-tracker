"""Build the website in docs/ from data/papers.json.

Usage: python scripts/build_site.py [--data FILE] [--out DIR]

Pages: index.html (daily picks), all.html (every paper, drawn from list.json), reviews.html,
weekly.html and w/<week>.html (reports, each also as plain Chinese text), about.html and
p/<paper>.html (one page per scored paper), plus the feeds feed.xml and weekly.xml.
Both languages are in every page; site.js switches between them. Everything that comes from
papers or models is escaped.
"""
import argparse
import csv
import hashlib
import json
import re
import shutil
from datetime import date
from html import escape
from itertools import groupby
from pathlib import Path
from urllib.parse import quote

import feeds
import headline
import score
import store

ROOT = store.ROOT
SITE = ROOT / "scripts" / "site"
BASE_URL = "https://flashdose.github.io/tme-tracker/"
MAX_DAYS = 14  # dates with picks on the front page
FEED_ITEMS = 50
HIDDEN_TYPES = score.SKIP_TYPES
SOURCE_NAMES = {"pubmed": "PubMed", "preprint": "bioRxiv / medRxiv", "crossref": "Crossref"}
SECTIONS = {"resistance": ("Immunotherapy resistance", "免疫治疗耐药"),
            "omics": ("Single-cell & spatial", "单细胞与空间组学")}
CRITERIA = {"human_functional": ("Human + functional", "人体样本 + 功能实验"),
            "new_finding": ("New finding", "新发现"),
            "reusable": ("Reusable", "数据或方法可复用"),
            "clinical": ("Clinical", "临床相关")}
STATES = {"selected": ("Selected", "入选"), "not_selected": ("Not selected", "未入选"),
          "irrelevant": ("Out of scope", "不在收录范围"), "review": ("Review", "综述"),
          "other": ("News or other", "新闻等"), "waiting": ("Not scored yet", "等待打分")}
BADGES = {"retracted": ("RETRACTED", "已撤稿"), "preprint": ("Preprint · not peer reviewed", "预印本 · 未经同行评议"),
          "reviewed": ("Peer-reviewed journal", "同行评议期刊"),
          "abstract": ("Abstract only", "只读到摘要")}


def t(en, zh=None):
    """One text in both languages (escaped); the English one alone when there is no translation."""
    if not zh:
        return escape(str(en))
    return f'<span class="en">{escape(str(en))}</span><span class="zh" lang="zh-CN">{escape(str(zh))}</span>'


def raw(en, zh):
    """The same for text that already is HTML."""
    return f'<span class="en">{en}</span><span class="zh" lang="zh-CN">{zh}</span>'


# ---------- facts about one paper ----------

def slug(key):
    """File name of a paper's page. The digest keeps apart DOIs that differ only in punctuation."""
    return re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-") + "-" + digest(key)[:4]


def sections(p):
    """The sections chosen by the model; before that, those matched by keyword."""
    found = (p.get("relevance") or {}).get("sections") if p.get("relevance") else p.get("tracks")
    return [s for s in SECTIONS if s in (found or [])]


def state(p):
    status = p.get("status", "pending")
    if status == "scored":
        return "selected" if p.get("selected") else "not_selected"
    if status == "irrelevant":
        return "irrelevant"
    if status == "unscored":
        return "review" if p.get("kind") == "review" else "other"
    return "waiting"


def paper_url(p):
    if p.get("doi"):
        return "https://doi.org/" + quote(p["doi"], safe="/:;().-_")
    return f"https://pubmed.ncbi.nlm.nih.gov/{quote(p.get('pmid', ''))}/"


def pmc_url(p):
    return f"https://pmc.ncbi.nlm.nih.gov/articles/{quote(p['pmcid'])}/" if p.get("pmcid") else ""


def who(p, most=1):
    names = p.get("authors") or []
    return ", ".join(names) if len(names) <= most + 1 else f"{', '.join(names[:most])} … {names[-1]}"


def has_page(p):
    return p.get("status") == "scored"


def why_not(p, numbers):
    """Why a scored paper was not selected, in both languages."""
    if p["score_total"] < numbers["select_threshold"]:
        return (f"Its score is below {numbers['select_threshold']}.", f"总分低于 {numbers['select_threshold']} 分。")
    return ("Its score is high enough, but a preprint also needs a clear result in one of the first two criteria.",
            "总分达到了，但预印本还需要在前两条标准中至少有一条明确达到。")


# ---------- pieces of HTML ----------

def pips(value):
    dots = "".join(f'<i class="{"f" if value - i >= 1 else "h" if value - i >= 0.5 else "e"}"></i>' for i in (0, 1))
    return f'<span class="pips" role="img" aria-label="{value:g} / 2">{dots}</span>'


def evidence(p):
    mean, labels = p["scores"]["mean"], p.get("labels") or []
    return '<ul class="evidence">' + "".join(
        f'<li{" class=on" if c in labels else ""}>{pips(mean[c])}{t(*CRITERIA[c])}</li>' for c in CRITERIA) + "</ul>"


def standing(p):
    """Retracted, preprint or peer reviewed; nothing for news and for papers not looked at yet."""
    if p.get("retracted"):
        return ["retracted", "preprint"] if store.is_preprint(p) else ["retracted"]
    return ["preprint"] if store.is_preprint(p) else ["reviewed"] if store.is_peer_reviewed(p) else []


def badges(p, basis=True):
    keys = standing(p) + (["abstract"] if basis and p.get("basis") == "abstract" and p.get("status") == "scored" else [])
    return '<p class="badges">' + "".join(
        f'<span class="badge {k}">{t(*BADGES[k])}</span>' for k in keys) + "</p>" if keys else ""


def meta(p, most=1, day=False):
    parts = [f'<span class="sec {s}">{t(*SECTIONS[s])}</span>' for s in sections(p)]
    parts += [escape(x) for x in (p.get("journal"), who(p, most), p.get("first_seen") if day else "") if x]
    return f'<p class="meta">{" · ".join(parts)}</p>'


def picture(p, up=""):
    """The graphical abstract, whole and unchanged, with the credit its licence asks for."""
    g = p.get("picture")
    if not g:
        return ""
    return (f'<figure><img src="{up}img/{escape(g["file"])}" alt="Graphical abstract of the paper" loading="lazy" decoding="async">'
            f'<figcaption>{t("Graphical abstract", "图形摘要")}: {escape(who(p))}, {escape(p.get("journal") or "")}, '
            f'<a href="{escape(g["license_url"])}">{escape(g["license"])}</a></figcaption></figure>')


def hero(day, key, p):
    """The headline of the day: one paper, large."""
    page, d = f"p/{slug(key)}.html", date.fromisoformat(day)
    section = (sections(p) or ["omics"])[0]
    art = picture(p) or f'<figure class="art"><img src="{section}.svg" alt=""></figure>'
    return f'''<section class="hero" aria-label="Headline"><div class="hero-in"><div class="hero-text">
<p class="kicker">{t(f"Headline · {d.day} {d:%B}", f"头条 · {d.month}月{d.day}日")}</p>
<h2><a href="{page}">{t(p["title"].rstrip("."), (p.get("title_zh") or "").rstrip("。"))}</a></h2>
<div class="lead clamp">{t(p["summary_en"], p.get("summary_zh"))}</div>
{meta(p)}{badges(p)}
<p class="actions"><a class="button main" href="{page}">{t("Summary and why it was selected", "完整总结和入选理由")}</a><a class="button" href="{escape(paper_url(p))}">{t("Original paper", "阅读原文")}</a></p>
</div>{art}</div></section>'''


def card(key, p, up=""):
    page = f"{up}p/{slug(key)}.html"
    original = f'<p class="original zh" lang="en">{escape(p["title"])}</p>' if p.get("title_zh") else ""
    shown = picture(p, up)
    return f'''<article class="paper{" with-picture" if shown else ""}" data-s="{" ".join(sections(p))}">
<div class="paper-text">{meta(p)}
<h3><a href="{page}">{t(p["title"], p.get("title_zh"))}</a></h3>{original}
{badges(p)}<div class="clamp">{t(p.get("summary_en", ""), p.get("summary_zh"))}</div>
{evidence(p)}
<p class="links"><a href="{page}">{t("Summary and why it was selected", "完整总结和入选理由")}</a><a href="{escape(paper_url(p))}">{t("Original paper", "原文")}</a></p></div>
{shown}</article>'''


def nice_date(day):
    d = date.fromisoformat(day)
    return (f"{d.day} {d:%B %Y}", f"{d.year}年{d.month}月{d.day}日 周{'一二三四五六日'[d.weekday()]}")


def layout(path, title, body, info, description="", top=""):
    up = "../" * path.count("/")
    nav = "".join(
        f'<a href="{up}{href}"{" aria-current=page" if href == path else ""}>{t(en, zh)}</a>'
        for href, en, zh in (("index.html", "Daily picks", "每日精选"), ("all.html", "All papers", "全部论文"),
                             ("weekly.html", "Weekly", "周报"), ("reviews.html", "Reviews", "综述"), ("about.html", "About", "说明")))
    late = "".join(f'<p class="notice">{t(*n)}</p>' for n in info["late"])
    updated = info["updated"]
    stamp = f'<span data-updated="{escape(updated)}">{escape(updated[:16].replace("T", " "))} UTC</span>' if updated else "?"
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta name="description" content="{escape(description or "New tumor microenvironment papers, screened, scored and summarised by AI.")}">
<title>{escape(title)}</title>
<link rel="icon" href="{up}favicon.svg" type="image/svg+xml">
<link rel="alternate" type="application/rss+xml" title="TME Paper Tracker: daily picks" href="{up}feed.xml">
<link rel="alternate" type="application/rss+xml" title="TME Paper Tracker: weekly reports" href="{up}weekly.xml">
<link rel="stylesheet" href="{up}style.css?v={info["version"]}">
<script src="{up}site.js?v={info["version"]}"></script>
</head>
<body>
<a class="skip" href="#main">{t("Skip to content", "跳到正文")}</a>
<header class="top"><div class="wrap"><a class="brand" href="{up}index.html">TME Paper Tracker</a>
<nav aria-label="Main">{nav}</nav><button type="button" data-lang-button>中文</button></div></header>
<main id="main">{top}<div class="wrap">
{late}{body}
</div></main>
<footer><div class="wrap"><p>{t("Last updated", "最后更新")}: {stamp} · RSS: <a href="{up}feed.xml">{t("daily picks", "每日精选")}</a>, <a href="{up}weekly.xml">{t("weekly reports", "周报")}</a></p>
<p>{t("Scores, summaries and translations are written by AI and can be wrong. This is not medical advice; the original paper is what counts.",
      "打分、总结和翻译由 AI 生成，可能有误。内容不构成医学建议，一切以原文为准。")}</p></div></footer>
</body>
</html>
'''


def buttons(kind, options):
    return "".join(f'<button type="button" data-{kind}="{value}" aria-pressed="{"false" if value else "true"}">{t(en, zh)}</button>'
                   for value, (en, zh) in options)


# ---------- pages ----------

def home(papers, info):
    listed = {k: p for k, p in papers.items() if not store.is_duplicate(p, papers)}
    picks = sorted(((k, p) for k, p in listed.items() if store.is_featured(p, papers)),
                   key=lambda kp: (kp[1]["first_seen"], kp[1]["score_total"], kp[0]), reverse=True)
    days = [(d, list(g)) for d, g in groupby(picks, key=lambda kp: kp[1]["first_seen"])][:MAX_DAYS]
    out = []
    for day, group in days:
        new = [p for p in listed.values() if p.get("first_seen") == day]
        waiting = sum(state(p) == "waiting" for p in new)
        note = (f"{len(group)} selected from {len(new)} new papers" + (f"; {waiting} not scored yet" if waiting else ""),
                f"从 {len(new)} 篇新论文中选出 {len(group)} 篇" + (f"；还有 {waiting} 篇等待打分" if waiting else ""))
        out.append(f'<section class="day"><header><h2>{t(*nice_date(day))}</h2><p class="soft">{t(*note)}</p></header>'
                   f'<div>{"".join(card(k, p) for k, p in group)}</div></section>')
    empty = "" if days else f'<p>{t("No papers have been selected yet.", "还没有入选的论文。")}</p>'
    return f'''<h1>{t("Tumor microenvironment papers worth reading", "值得读的肿瘤微环境论文")}</h1>
<p class="read">{t("New papers on immunotherapy resistance and on single-cell and spatial studies of the tumor microenvironment. Each is scored on four criteria; the dots show how well it meets them.",
                   "关于免疫治疗耐药，以及用单细胞和空间组学研究肿瘤微环境的新论文。每篇按四条标准打分，圆点表示达到的程度。")}</p>
<div class="tools">{buttons("section", [("", ("All", "全部")), *SECTIONS.items()])}</div>
{empty}{"".join(out)}
<p id="none" hidden>{t("No recent picks in this section.", "这个栏目近期没有入选论文。")}</p>
<p class="day"><a href="all.html">{t("See all papers, including those not selected", "查看全部论文，包括未入选的")}</a></p>'''


def list_rows(papers):
    rows = []
    for key, p in sorted(papers.items(), key=lambda kp: (kp[1].get("first_seen", ""), kp[1].get("entered", ""), kp[0]), reverse=True):
        if store.is_duplicate(p, papers):
            continue
        kind = state(p)
        row = {"t": p["title"], "z": p.get("title_zh") or "", "j": p.get("journal") or "", "a": who(p),
               "d": p.get("first_seen") or "", "s": sections(p), "k": kind,
               "u": f"p/{slug(key)}.html" if has_page(p) else paper_url(p)}
        if has_page(p):
            row["n"] = p["score_total"]
        if kind == "irrelevant":
            row["r"] = p["relevance"]["reason"]
        row["f"] = standing(p)
        rows.append(row)
    return rows


def all_page(info):
    names = json.dumps({"sections": SECTIONS, "states": STATES, "badges": BADGES}, ensure_ascii=False)
    states = [("", ("Any status", "全部状态")), *STATES.items()]
    hint = ("Search title, journal or author", "搜索标题、期刊或作者")
    return f'''<h1>{t("All papers", "全部论文")}</h1>
<p class="read">{t("Everything the searches found, newest first. Papers that were set aside show the reason given by the AI.",
                   "检索到的所有论文，最新的在前。被排除的论文会显示 AI 给出的理由（英文）。")}</p>
<div class="tools"><input id="q" type="search" autocomplete="off" placeholder="{hint[0]}" aria-label="{hint[0]}" data-hint-en="{hint[0]}" data-hint-zh="{hint[1]}"></div>
<div class="tools">{buttons("section", [("", ("Both sections", "两个栏目")), *SECTIONS.items()])}</div>
<div class="tools">{buttons("state", states)}</div>
<p class="soft" id="count" aria-live="polite">{t("Loading…", "加载中…")}</p>
<noscript><p class="notice">This list needs JavaScript. The daily picks work without it.</p></noscript>
<div id="list" data-src="list.json?v={info["data_version"]}" data-names="{escape(names)}"></div>
<p><button type="button" id="more" hidden>{t("Show more", "显示更多")}</button></p>'''


def reviews_page(papers):
    found = sorted(((k, p) for k, p in papers.items() if state(p) == "review" and not store.is_duplicate(p, papers)),
                   key=lambda kp: (kp[1]["first_seen"], kp[0]), reverse=True)
    items = "".join(
        f'<article class="paper" data-s="{" ".join(sections(p))}">{meta(p, day=True)}'
        f'<h3><a href="{escape(paper_url(p))}">{t(p["title"], p.get("title_zh"))}</a></h3>{badges(p)}'
        + (f'<p class="links"><a href="{escape(pmc_url(p))}">{t("Free full text", "免费全文")}</a></p>' if pmc_url(p) else "")
        + "</article>" for k, p in found)
    return f'''<h1>{t("Reviews", "综述")}</h1>
<p class="read">{t("Recent reviews on the two sections. They are screened for relevance but not scored, because the criteria are made for original research.",
                   "两个栏目的近期综述。只判断是否相关，不打分，因为四条标准是为原创研究设计的。")}</p>
<div class="tools">{buttons("section", [("", ("All", "全部")), *SECTIONS.items()])}</div>
{items or f'<p>{t("No reviews have been screened yet.", "还没有筛选过的综述。")}</p>'}
<p id="none" hidden>{t("No reviews in this section yet.", "这个栏目还没有综述。")}</p>'''


def paper_page(key, p, papers, numbers):
    runs, mean = p["scores"]["runs"], p["scores"]["mean"]
    shown = runs[p["scores"].get("shown_run", 0)]
    selected, zh = p.get("selected"), p.get("reasons_zh") or {}
    head = [badges(p, basis=False)]
    if p.get("retracted"):
        head.append(f'<p class="notice">{t("This paper has been retracted. Do not rely on its results.", "这篇论文已被撤稿，请不要引用其结果。")}</p>')
    twin = p.get("preprint_of") or p.get("published_as") if (p.get("preprint_of") or p.get("published_as")) in papers else None
    if twin:
        q = papers[twin]
        href = f"{slug(twin)}.html" if has_page(q) else paper_url(q)
        text = ("A peer-reviewed version has been published", "已有正式发表的版本") if p.get("preprint_of") else ("Preprint version", "预印本版本")
        head.append(f'<p>{t(*text)}: <a href="{escape(href)}">{escape(q["title"])}</a></p>')
    links = f'<a class="button main" href="{escape(paper_url(p))}">{t("Original paper", "阅读原文")}</a>'
    if pmc_url(p):
        links += f'<a class="button" href="{escape(pmc_url(p))}">{t("Free full text", "免费全文")}</a>'
    if p.get("pmid") and p.get("doi"):
        links += f'<a class="button" href="https://pubmed.ncbi.nlm.nih.gov/{escape(p["pmid"])}/">PubMed</a>'
    basis = (("Written by AI from the open full text.", "由 AI 根据开放全文撰写。") if p.get("basis") == "fulltext"
             else ("Written by AI from the abstract only; details in the full text are not covered.", "由 AI 只根据摘要撰写，没有读到全文。"))
    checked = (("A second AI pass compared it with that text, sentence by sentence.", "英文总结另由 AI 对照同一份原文逐句核对过，中文译自英文。")
               if p.get("summary_checked") in ("ok", "corrected") else
               ("It has not been checked against the paper.", "没有对照原文核对过。"))
    summary = (f'<h2>{t("Summary", "总结")}</h2><p class="read">{t(p["summary_en"], p.get("summary_zh"))}</p>'
               f'<p class="soft">{t(*basis)} {t(*checked)}</p>') if p.get("summary_en") else ""
    verdict = t("Why it was selected", "为什么入选") if selected else t("Why it was not selected", "为什么没有入选")
    note = "" if selected else f" {t(*why_not(p, numbers))}"
    if shown.get("signature_only"):
        cut = numbers["signature_penalty"]
        note += " " + t(f"{cut} points were taken off: a computed signature from public data without validation.",
                        f"扣了 {cut} 分：只用公开数据做计算得出的签名，没有验证。")
    rows = "".join(f'<div><dt>{pips(mean[c])}{t(*CRITERIA[c])} <span class="soft">{mean[c]:g} / 2</span></dt>'
                   f'<dd>{t(shown[c]["reason"], zh.get(c))}</dd></div>' for c in CRITERIA)
    totals = ", ".join(f"{r['total']:g}" for r in runs)
    return f'''<article>{"".join(head)}{meta(p, 8)}
<h1>{t(p["title"], p.get("title_zh"))}</h1>{f'<p class="original zh" lang="en">{escape(p["title"])}</p>' if p.get("title_zh") else ""}
<div class="actions">{links}</div>
{picture(p, "../")}
{summary}
<h2>{verdict}</h2>
<p>{t("Score", "总分")} <strong>{p["score_total"]:g} / 8</strong>.{note}</p>
<dl class="criteria">{rows}</dl>
<p class="soft">{t(f"Scored {len(runs)} times independently (totals: {totals}). The dots show the averages; the reasons come from one of the runs. "
                   f"Model {shown.get('model', p.get('model'))}, rules version {p.get('rules_version')}, added {p.get('first_seen')}.",
                   f"独立打分 {len(runs)} 次（总分 {totals}）。圆点是平均值，理由取自其中一次。"
                   f"模型 {shown.get('model', p.get('model'))}，规则版本 {p.get('rules_version')}，收录于 {p.get('first_seen')}。")}
<a href="../about.html">{t("How papers are scored", "打分标准")}</a></p></article>'''


# ---------- weekly reports ----------

def report_title(r):
    a, b = date.fromisoformat(r["from"]), date.fromisoformat(r["to"])
    return (f"TME weekly, {a.day} {a:%B} to {b.day} {b:%B} {b.year}",
            f"肿瘤微环境文献周报（{a.year}年{a.month}月{a.day}日至{b.month}月{b.day}日）")


def load_reports(data_dir, papers):
    """Newest first, without papers that were retracted or lost their selection since."""
    def still(keys):
        return [k for k in keys if k in papers and has_page(papers[k]) and papers[k].get("selected") and not papers[k].get("retracted")]
    out = []
    for path in sorted((data_dir / "weekly").glob("*.json"), reverse=True):
        r = store.load_json(path, None)
        shown = still(r["picks"])
        r["picks"], r["others"] = shown, still(r.get("others", []))
        r["sections"] = {s: [x for x in items if set(x["papers"]) <= set(shown)] for s, items in r["sections"].items()}
        out.append(r)
    return out


def report_note(r):
    n, passed = len(r["picks"]), len(r["picks"]) + len(r["others"])
    return (f"{n} picks of the week; {passed} of {r['new']} new papers were selected",
            f"本周精选 {n} 篇；{r['new']} 篇新论文中共入选 {passed} 篇")


def report_page(r, papers):
    def item(k):
        p = papers[k]
        return (f'<li><a href="../p/{slug(k)}.html">{t(p["title"], p.get("title_zh"))}</a> '
                f'<span class="soft">{escape(p.get("journal") or "")}</span>'
                + (f' <span class="badge preprint">{t(*BADGES["preprint"])}</span>' if store.is_preprint(p) else "") + "</li>")

    def cite(keys):
        links = ", ".join(f'<a href="../p/{slug(k)}.html">{escape(who(papers[k]) or "paper")}, {escape(papers[k].get("journal") or "")}</a>' for k in keys)
        return f' <span class="soft">[{links}]</span>'
    trends = "".join(f'<h2 class="{s}">{t(*SECTIONS[s])}</h2><ul class="read">'
                     + "".join(f'<li>{t(x["en"], x["zh"])}{cite(x["papers"])}</li>' for x in r["sections"][s]) + "</ul>"
                     for s in SECTIONS if r["sections"].get(s))
    rest = len(r["others"])
    others = (f'<details><summary>{t(f"The other {rest} selected papers of the week", f"本周其余 {rest} 篇入选论文")}</summary>'
              f'<ul>{"".join(item(k) for k in r["others"])}</ul></details>') if r["others"] else ""
    return f'''<h1>{t(*report_title(r))}</h1>
<p>{t(*report_note(r))}{t(".", "。")} <a href="{r["week"].lower()}.txt">{t("Plain text in Chinese", "中文纯文本版")}</a></p>
<h2>{t("Picks of the week", "本周精选")}</h2>
<p class="soft">{t("At most 10, by score, with room for both sections and for papers whose full text is not open.", "最多 10 篇，按分数选出，并为两个栏目和没有开放全文的论文留了名额。")}</p>
<ol class="picks">{"".join(f"<li>{card(k, papers[k], '../')}</li>" for k in r["picks"])}</ol>
{others}
{trends}
<p class="soft">{t("The overview was written by AI from the summaries on this site. A second AI pass compared each sentence with the summaries of the cited papers, not with the papers themselves, and removed what they do not support. Errors are still possible.",
                   "概述由 AI 根据本站的总结撰写，再由 AI 逐句对照所引论文在本站的总结（不是论文原文）核对一遍，删掉没有依据的句子。仍可能有误。")}</p>'''


def report_text(r, papers):
    """The report as plain Chinese text, ready to paste."""
    number = {k: i for i, k in enumerate(r["picks"], 1)}
    lines = [report_title(r)[1], "", report_note(r)[1] + "。", ""]
    for s in SECTIONS:
        if r["sections"].get(s):
            lines += [f"【{SECTIONS[s][1]}】"] + [
                f"• {x['zh']}（见论文 {'、'.join(str(number[k]) for k in x['papers'])}）" for x in r["sections"][s]] + [""]
    lines += ["【本周精选】"]
    for k, i in number.items():
        p = papers[k]
        note = "，预印本，未经同行评议" if store.is_preprint(p) else ""
        lines += [f"{i}. {p.get('title_zh') or p['title']}", f"{p['title']}", f"{p.get('journal') or ''}{note}",
                  p.get("summary_zh") or p.get("summary_en") or "", f"原文：{paper_url(p)}", ""]
    return "\n".join(lines + ["以上内容由 AI 生成，可能有误，不构成医学建议，请以原文为准。", f"网站：{BASE_URL}", ""])


def weekly_page(reports):
    items = "".join(f'<li><a href="w/{r["week"].lower()}.html">{t(*report_title(r))}</a> <span class="soft">{t(*report_note(r))}</span></li>' for r in reports)
    return f'''<h1>{t("Weekly reports", "周报")}</h1>
<p class="read">{t("Every Monday: the picks of the past week and what they show together, with a link to the papers behind each sentence.",
                   "每周一发布：上一周的精选论文，以及它们共同说明了什么。每句话都附有所依据的论文链接。")}</p>
{f"<ul>{items}</ul>" if items else f'<p>{t("The first report has not been written yet.", "第一期周报还没有生成。")}</p>'}'''


# ---------- feeds ----------

def daily_feed(papers, updated):
    picks = sorted(((k, p) for k, p in papers.items() if store.is_featured(p, papers)),
                   key=lambda kp: (kp[1].get("scored_at") or kp[1]["first_seen"], kp[0]), reverse=True)[:FEED_ITEMS]
    return feeds.rss(BASE_URL + "feed.xml", BASE_URL, "TME Paper Tracker: daily picks",
                     "New tumor microenvironment papers, selected and summarised by AI.",
                     [feeds.paper_item(p, f"{BASE_URL}p/{slug(k)}.html", paper_url(p)) for k, p in picks], updated)


def weekly_feed(reports, papers, updated):
    items = []
    for r in reports[:FEED_ITEMS]:
        body = [escape(x["en"]) for s in SECTIONS for x in r["sections"].get(s, [])] + [escape(x["zh"]) for s in SECTIONS for x in r["sections"].get(s, [])]
        body += [f'<a href="{BASE_URL}p/{slug(k)}.html">{escape(papers[k]["title"])}</a>' for k in r["picks"]]
        items.append({"title": report_title(r)[0], "link": f"{BASE_URL}w/{r['week'].lower()}.html",
                      "date": r["generated_at"], "html": feeds.paragraphs(*body, "Written by AI; check the original papers.")})
    return feeds.rss(BASE_URL + "weekly.xml", BASE_URL + "weekly.html", "TME Paper Tracker: weekly reports",
                     "What the selected tumor microenvironment papers of each week show together.", items, updated)


# ---------- measured quality, for the about page ----------

def read_csv(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def agreement(answers, papers):
    """answers: {key: "yes"/"no"}. Compare with the site's present decisions.
    eval/agreement.R uses a fresh run of scripts/score_eval.py instead, so its figures can differ a little."""
    pairs = [(a, "yes" if papers[k].get("selected") else "no") for k, a in answers.items()
             if k in papers and state(papers[k]) != "waiting"]
    n = len(pairs)
    if not n:
        return None
    same = sum(a == b for a, b in pairs) / n
    chance = sum((sum(a == v for a, _ in pairs) / n) * (sum(b == v for _, b in pairs) / n) for v in ("yes", "no"))
    return {"n": n, "agree": round(same * n), "share": same, "kappa": (same - chance) / (1 - chance) if chance < 1 else None}


def quality(papers, folder):
    out = []
    recall = read_csv(folder / "recall_test.csv")
    if recall:
        hits = sum(r["found"] == "1" for r in recall)
        out.append((f"Coverage: the searches find {hits} of {len(recall)} benchmark papers ({hits / len(recall):.0%}). The benchmark was taken from the reference lists of recent reviews.",
                    f"查全率：基准集的 {len(recall)} 篇论文中，检索式找到 {hits} 篇（{hits / len(recall):.0%}）。基准集取自近期综述的参考文献。"))
    else:
        out.append(("Coverage: not measured yet. The benchmark papers still have to be chosen.", "查全率：还没有测量，基准论文尚未选定。"))
    reference = {r["key"]: r["selected"] for r in read_csv(folder / "reference_ai.csv") if r["split"] == "test"}
    ai = agreement(reference, papers)
    if ai:
        kappa = "" if ai["kappa"] is None else f", kappa {ai['kappa']:.2f}"
        part = "" if ai["n"] == len(reference) else f" ({len(reference) - ai['n']} of the {len(reference)} test papers are not scored yet)"
        part_zh = "" if ai["n"] == len(reference) else f"（检验用的 {len(reference)} 篇里还有 {len(reference) - ai['n']} 篇没打分）"
        out.append((f"Agreement with a second AI: {ai['agree']} of {ai['n']} decisions ({ai['share']:.0%}{kappa}){part}. Claude judged these papers before any score existed, by the first version of the rules; the wording of the rules was then improved with 30 other papers. The score of one test paper had been seen by then, and the 30 papers were tested again after a change of model and of one setting. "
                    "Two AIs agreeing shows that the rules are applied consistently, not that the decisions are right.",
                    f"与另一个 AI 的一致率：{ai['n']} 篇中有 {ai['agree']} 篇一致（{ai['share']:.0%}{kappa}）{part_zh}。Claude 在打分之前按规则第 1 版独立判断；之后用另外 30 篇论文改进了规则的措辞，改之前有 1 篇检验论文的分数已被看到；换模型和改一项设置之后，又用这 30 篇重新测过。两个 AI 一致，只说明规则执行得稳定，不等于判断正确。"))
    labels = {r["key"]: r["select_yes_no"].strip().lower() for r in read_csv(folder / "labels_user.csv")}
    human = agreement({k: v for k, v in labels.items() if v in ("yes", "no")}, papers)
    if human:
        kappa = "" if human["kappa"] is None else f", kappa {human['kappa']:.2f}"
        out.append((f"Agreement with a human reader: {human['agree']} of {human['n']} decisions ({human['share']:.0%}{kappa}).",
                    f"与人工判断的一致率：{human['n']} 篇中有 {human['agree']} 篇一致（{human['share']:.0%}{kappa}）。"))
    else:
        out.append(("Agreement with a human reader: not measured yet.", "与人工判断的一致率：还没有测量。"))
    return out


def about_page(papers, cfg, numbers, folder):
    def terms(words):
        return ", ".join(escape(w) for w in words)
    tracks = "".join(f'<li>{t(*SECTIONS[name])}: {" + ".join(f"({terms(g)})" for g in track["groups"])}</li>' for name, track in cfg["tracks"].items())
    journals = terms(j["name"] for j in cfg["crossref_journals"])
    levels = (("human_functional", ("neither", "都没有"), ("only one, or for different claims", "只有其一，或支持的不是同一个结论"), ("both, for the same claim", "两者都有，支持同一个结论")),
              ("new_finding", ("repeats what is known", "重复已知结论"), ("extends what is known", "扩展已知结论"), ("a clearly new cell state, mechanism or resistance model", "明确的新细胞状态、机制或耐药模型")),
              ("reusable", ("none, or only public data re-used", "没有，或只用了公开数据"), ("partly, or limited access", "部分可用，或获取受限"), ("the study's own data or method are open", "自己的数据或方法公开可用")),
              ("clinical", ("none", "没有"), ("indirect", "间接相关"), ("own patient cohort, trial samples or marker validation", "自己的患者队列、试验样本或标志物验证")))
    table = "".join(f"<tr><th scope=row>{t(*CRITERIA[c])}</th>" + "".join(f"<td>{t(*x)}</td>" for x in row) + "</tr>" for c, *row in levels)
    q = "".join(f"<li>{t(*x)}</li>" for x in quality(papers, folder))
    n = numbers
    return f'''<h1>{t("About this site", "关于本站")}</h1>
<div class="read">
<p>{t("An automatic tracker of new tumor microenvironment (TME) papers for people working in tumor immunology. It is updated once a day. No person checks the individual papers.",
      "自动追踪肿瘤微环境（TME）新论文的网站，面向肿瘤免疫方向的研究者。每天更新一次，没有人工逐篇审核。")}</p>
<h2>{t("Where the papers come from", "论文来源")}</h2>
<ul>
<li>PubMed</li>
<li>{raw("bioRxiv and medRxiv preprints, through Europe PMC", "bioRxiv 和 medRxiv 预印本，经 Europe PMC 获取")}</li>
<li>{raw(f"New articles registered with Crossref by {journals}. These records often have no abstract, so they are picked by words in the title; news, comments and corrections are left out.",
         f"以下期刊在 Crossref 新登记的文章：{journals}。这些记录常常没有摘要，所以按标题里的词初选，并排除新闻、评论和更正。")}</li>
</ul>
<p>{t("PubMed and preprints are searched in title and abstract for a TME term together with the terms of a section:", "PubMed 和预印本按标题和摘要检索，需要同时含有 TME 词和栏目词：")}</p>
<ul><li>TME: {terms(cfg["tme_terms"])}</li>{tracks}</ul>
<h2>{t("How papers are selected", "怎样筛选")}</h2>
<ol>
<li>{t("A language model decides whether the paper really studies the TME, and in which section it belongs.", "语言模型先判断论文是否真的研究 TME，以及属于哪个栏目。")}</li>
<li>{t(f"The same model then scores original research on four criteria, 0 to 2 points each, at least twice and independently. It reads the open full text when there is one, otherwise the abstract.",
       "再由同一个模型按四条标准给原创研究打分，每条 0–2 分，至少独立打两次。有开放全文就读全文，否则读摘要。")}</li>
<li>{t(f"Papers with an average total of {n['select_threshold']} or more are selected. If two totals differ by {n['third_run_gap']} or more, a third run decides by the median. "
       f"Signatures computed only from public data without validation lose {n['signature_penalty']} points. Preprints also need a clear result in one of the first two criteria.",
       f"平均总分达到 {n['select_threshold']} 分入选。两次总分相差 {n['third_run_gap']} 分或以上时打第三次，取中位数。"
       f"只用公开数据计算签名、没有验证的扣 {n['signature_penalty']} 分。预印本还必须在前两条标准中至少有一条明确达到。")}</li>
<li>{t("Selected papers get a short summary. The model then compares it with the paper and corrects it; then it is translated into Chinese.", "入选论文由模型写一段英文总结，再对照原文核对并改正，最后译成中文。")}</li>
</ol></div>
<div class="scroll"><table><thead><tr><th scope=col>{t("Criterion", "标准")}</th><th scope=col>0</th><th scope=col>1</th><th scope=col>2</th></tr></thead><tbody>{table}</tbody></table></div>
<div class="read">
<h2>{t("Labels, headline and pictures", "标签、头条和配图")}</h2>
<ul>
<li>{t("“Peer-reviewed journal” means that the paper is a research article or review in a journal. It is judged by the source; the review record of the single paper is not checked. bioRxiv and medRxiv papers are marked as preprints.",
       "“同行评议期刊”表示论文是发表在期刊上的研究或综述。这是按来源判断的，没有逐篇核实审稿记录。bioRxiv 和 medRxiv 的论文标为预印本。")}</li>
<li>{t("The headline is the paper with the highest score among the picks of the last 7 days that has not been a headline before. It changes once a day.",
       "头条是最近 7 天的入选论文中分数最高、还没当过头条的一篇，每天换一次。")}</li>
<li>{t("Pictures are the authors’ own graphical abstracts, taken unchanged from PubMed Central when a Creative Commons licence allows it. Most papers have none, and it can take weeks until a paper is there.",
       "配图是作者自己的图形摘要，在知识共享许可允许时从 PubMed Central 原样取用。多数论文没有，而且可能要等几周才能取到。")}</li>
</ul>
<h2>{t("How well does it work?", "效果如何？")}</h2><ul>{q}</ul>
<h2>{t("Limits", "局限")}</h2>
<ul>
<li>{t("Papers that use none of the search terms in the title or abstract are missed.", "标题和摘要里没有出现检索词的论文会被漏掉。")}</li>
<li>{t("Without an open full text, the score rests on the abstract, which often does not mention data access or validation experiments.", "没有开放全文时只能根据摘要打分，而摘要常常不提数据获取方式或验证实验。")}</li>
<li>{t("The score measures four specific things. It does not judge the quality or correctness of a study, and a paper that is not selected can still be important.", "分数只反映四个方面，不评价研究的质量或对错。没有入选的论文也可能很重要。")}</li>
<li>{t("Retractions are marked when PubMed or Crossref reports them, which can take time.", "撤稿信息来自 PubMed 和 Crossref，标注可能滞后。")}</li>
</ul>
<h2>{t("Use of AI", "AI 使用声明")}</h2>
<p>{t("Relevance, scores, reasons, summaries and Chinese translations are generated by DeepSeek models. They can contain errors. Nothing here is medical advice. Always check the original paper before citing or acting on it.",
      "相关性判断、打分、理由、总结和中文翻译都由 DeepSeek 模型生成，可能有误。本站内容不构成医学建议，引用或据此行动之前请核对原文。")}</p>
<p>{t("Original abstracts are not reproduced here. The code, the rules and all scores are open:", "本站不转载论文原始摘要。代码、规则和全部打分都是公开的：")} <a href="https://github.com/FlashDose/tme-tracker">github.com/FlashDose/tme-tracker</a></p>
</div>'''


# ---------- putting it together ----------

def late_sources(states):
    """One warning per source whose last run failed."""
    out = []
    for name, s in states.items():
        if not s.get("ok"):
            since = (s.get("last_success") or "")[:10]
            label = SOURCE_NAMES.get(name, name)
            out.append((f"{label} could not be updated" + (f"; its papers are complete up to {since}." if since else "."),
                        f"{label} 没有更新成功" + (f"，论文只更新到 {since}。" if since else "。")))
    return out


def digest(*texts):
    return hashlib.sha256("".join(texts).encode()).hexdigest()[:10]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, help="papers JSON (default: data/papers.json)")
    ap.add_argument("--out", type=Path, default=ROOT / "docs", help="output directory")
    args = ap.parse_args(argv)
    data = args.data or store.PAPERS
    if not data.exists():  # never publish an empty site by accident
        raise FileNotFoundError(data)
    cfg = store.load_json(ROOT / "config" / "queries.json", None)
    numbers, _ = score.load_rules()
    papers = {k: p for k, p in store.load_json(data, {}).items() if not HIDDEN_TYPES & set(p.get("types") or [])}
    states = store.load_json(data.with_name("sources.json"), {})
    rows = json.dumps(list_rows(papers), ensure_ascii=False, separators=(",", ":"))
    info = {"late": late_sources(states), "updated": max((s.get("last_success") or "" for s in states.values()), default=""),
            "version": digest(*(f.read_text("utf-8") for f in sorted(SITE.iterdir()))), "data_version": digest(rows)}

    pictures = {k: g for k, g in store.load_json(data.with_name("images.json"), {}).items()
                if "file" in g and (data.with_name("images") / g["file"]).exists()}
    for k, p in papers.items():
        p["picture"] = pictures.get(k) if store.is_featured(p, papers) else None
    top = headline.current(papers, store.load_json(data.with_name("headlines.json"), {}))

    reports = load_reports(data.parent, papers)
    pages = {
        "index.html": ("TME Paper Tracker", home(papers, info)),
        "all.html": ("All papers | TME Paper Tracker", all_page(info)),
        "weekly.html": ("Weekly reports | TME Paper Tracker", weekly_page(reports)),
        "reviews.html": ("Reviews | TME Paper Tracker", reviews_page(papers)),
        "about.html": ("About | TME Paper Tracker", about_page(papers, cfg, numbers, ROOT / "eval")),
    }
    for key, p in papers.items():
        if has_page(p):
            pages[f"p/{slug(key)}.html"] = (f"{p['title']} | TME Paper Tracker", paper_page(key, p, papers, numbers))

    for r in reports:
        pages[f"w/{r['week'].lower()}.html"] = (f"{report_title(r)[0]} | TME Paper Tracker", report_page(r, papers))

    for name in ("p", "w", "img"):  # without pages of papers that are gone
        shutil.rmtree(args.out / name, ignore_errors=True)
        (args.out / name).mkdir(parents=True)
    for path, (title, body) in pages.items():
        first = hero(*top, papers[top[1]]) if top and path == "index.html" else ""
        (args.out / path).write_text(layout(path, title, body, info, top=first), "utf-8")
    (args.out / "list.json").write_text(rows, "utf-8")
    (args.out / "feed.xml").write_text(daily_feed(papers, info["updated"]), "utf-8")
    (args.out / "weekly.xml").write_text(weekly_feed(reports, papers, info["updated"]), "utf-8")
    for r in reports:
        (args.out / "w" / f"{r['week'].lower()}.txt").write_text(report_text(r, papers), "utf-8")
    for p in papers.values():
        if p["picture"]:
            shutil.copyfile(data.with_name("images") / p["picture"]["file"], args.out / "img" / p["picture"]["file"])
    for f in SITE.iterdir():
        shutil.copyfile(f, args.out / f.name)
    where = "docs/" if args.out == ROOT / "docs" else args.out
    print(f"built {len(pages)} pages in {where}: {len(papers)} papers, "
          f"{sum(store.is_featured(p, papers) for p in papers.values())} selected")


if __name__ == "__main__":
    main()
