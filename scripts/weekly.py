"""Write the weekly report into data/weekly/<year>-W<week>.json.

Usage: python scripts/weekly.py [--week 2026-W52]

Run every day after scoring: it writes the report of the last complete week (Monday to
Sunday, by the day the papers were first seen) when there is none yet, so a missed Monday is
made up for. With --week a week that is still going on can be reported, too; that report is
written again when the week is over.

The program chooses at most 10 picks by score and lists the other selected papers apart. Only
the few sentences about the picks of each section are written by the model; each cites its papers, is checked against them, and is dropped when it
is not supported. All calls go through llm.py (off-peak hours and spending caps).
"""
import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone

import llm as llm_module
import score
import store
from score import BadOutput, is_text, require

PROMPT_FILE = store.ROOT / "config" / "weekly.md"
PROMPTS = ("trends", "verify", "translate")
MIN_PAPERS = 3  # fewer papers in a section say nothing together
MAX_STATEMENT = 400
MAX_PICKS = 10
MIN_PER_SECTION = 3
MIN_ABSTRACT_ONLY = 2


def folder():
    return store.PAPERS.with_name("weekly")


def load_prompts():
    parts = re.split(r"^## +(.+?) *$", PROMPT_FILE.read_text("utf-8"), flags=re.M)
    found = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}
    return {name: found[f"Prompt: {name}"] for name in PROMPTS}


def week_days(name):
    """(Monday, Sunday) of a week such as "2026-W52"."""
    year, week = re.fullmatch(r"(\d{4})-W(\d{2})", name).groups()
    return date.fromisocalendar(int(year), int(week), 1), date.fromisocalendar(int(year), int(week), 7)


def last_week(today):
    year, week, _ = (today - timedelta(days=7)).isocalendar()
    return f"{year}-W{week:02d}"


def picks_of(papers, start, end):
    """Selected papers first seen in the week, best score first."""
    found = [(k, p) for k, p in papers.items()
             if store.is_featured(p, papers) and start.isoformat() <= p.get("first_seen", "") <= end.isoformat()]
    return sorted(found, key=lambda kp: store.rank(*kp))


def choose(ranked):
    """At most MAX_PICKS of the week's papers. The best ones, but with room for each section and for
    papers that were scored from the abstract alone, which have less chance of a high score."""
    chosen = {}

    def add(rows, least):
        have = sum(k in chosen for k, _ in rows)
        for k, p in rows:
            if have < least and len(chosen) < MAX_PICKS and k not in chosen:
                chosen[k] = p
                have += 1
    add([(k, p) for k, p in ranked if p.get("basis") == "abstract"], MIN_ABSTRACT_ONLY)
    for section in ("resistance", "omics"):
        add([(k, p) for k, p in ranked if section in p["relevance"]["sections"]], MIN_PER_SECTION)
    add(ranked, MAX_PICKS)
    return [(k, p) for k, p in ranked if k in chosen]


def material(rows):
    """rows: [(id, paper)]. The site's own English summaries, never the original abstracts."""
    text = "\n\n".join(f"[{i}] {p['title']}\nSummary: {p.get('summary_en', '')}" for i, p in rows)
    return "<papers>\n" + re.sub(r"<\s*/?\s*papers\b[^<>]*>?", " ", text, flags=re.I) + "\n</papers>"


def check_statements(data, ids):
    items = data.get("statements")
    require(isinstance(items, list) and 1 <= len(items) <= 6, "statements missing")
    out = []
    for item in items:
        require(isinstance(item, dict) and is_text(item.get("text"), MAX_STATEMENT), "statement missing or too long")
        cited = item.get("papers")
        require(isinstance(cited, list) and cited and all(isinstance(c, str) and c in ids for c in cited),
                "every statement must cite papers from the list")
        out.append({"text": item["text"].strip(), "papers": list(dict.fromkeys(cited))})
    return out


def check_verdicts(data, n):
    checks = data.get("checks")
    require(isinstance(checks, list) and len(checks) == n, "one check per sentence is needed")
    require(all(isinstance(c, dict) and c.get("number") == i and isinstance(c.get("supported"), bool)
                for i, c in enumerate(checks, 1)), "checks must be numbered and true or false")
    return [c["supported"] for c in checks]


def check_translations(data, n):
    texts = data.get("translations")
    require(isinstance(texts, list) and len(texts) == n and all(is_text(t, MAX_STATEMENT) for t in texts),
            "one translation per sentence is needed")
    return [t.strip() for t in texts]


def ask(client, prompts, step, model, user, validate, thinking=False):
    """One validated answer; unusable output is asked for once more."""
    for attempt in (1, 2):
        content = client.chat(f"weekly_{step}", model, prompts[step], user, thinking, 16000 if thinking else 3000)
        try:
            try:
                data = json.loads(content)
            except ValueError:
                raise BadOutput("not valid JSON") from None
            require(isinstance(data, dict), "not a JSON object")
            return validate(data)
        except BadOutput as e:
            if attempt == 2:
                raise BadOutput(f"{step}: {e}") from None


def write_section(client, prompts, rows, log):
    """Checked statements about one section: [{en, zh, papers: [keys]}]."""
    ids = {f"p{i}": (k, p) for i, (k, p) in enumerate(rows, 1)}
    listing = material([(i, p) for i, (_, p) in ids.items()])
    drafts = ask(client, prompts, "trends", client.strong, listing, lambda d: check_statements(d, ids), thinking=True)
    numbered = "\n".join(f"{i}. {s['text']} [cites {', '.join(s['papers'])}]" for i, s in enumerate(drafts, 1))
    verdicts = ask(client, prompts, "verify", client.strong, f"{listing}\n\nSentences:\n{numbered}",
                   lambda d: check_verdicts(d, len(drafts)), thinking=True)
    kept = [s for s, ok in zip(drafts, verdicts) if ok]
    if len(kept) < len(drafts):
        log(f"dropped {len(drafts) - len(kept)} of {len(drafts)} sentences that the cited papers do not support")
    if not kept:
        return []
    plain = "\n".join(f"{i}. {s['text']}" for i, s in enumerate(kept, 1))
    zh = ask(client, prompts, "translate", client.fast, plain, lambda d: check_translations(d, len(kept)))
    return [{"en": s["text"], "zh": z, "papers": [ids[i][0] for i in s["papers"]]} for s, z in zip(kept, zh)]


def write_report(name, papers, client, log=print):
    start, end = week_days(name)
    ranked = picks_of(papers, start, end)
    picks = choose(ranked)
    new = [p for p in papers.values() if start.isoformat() <= p.get("first_seen", "") <= end.isoformat()
           and not store.is_duplicate(p, papers)]
    prompts, sections = load_prompts(), {}
    for section in store.load_json(score.QUERIES, None)["tracks"]:
        rows = [(k, p) for k, p in picks if section in p["relevance"]["sections"]]
        sections[section] = write_section(client, prompts, rows, log) if len(rows) >= MIN_PAPERS else []
    return {"week": name, "from": start.isoformat(), "to": end.isoformat(), "new": len(new),
            "picks": [k for k, _ in picks], "others": [k for k, _ in ranked if (k, papers[k]) not in picks],
            "sections": sections, "model": client.strong,
            "generated_at": client.clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def is_final(report):
    return report["generated_at"][:10] > report["to"]


def main(argv=None, client=None, log=print, today=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", help="for example 2026-W52 (default: the last complete week)")
    args = ap.parse_args(argv)
    today = today or datetime.now(timezone.utc).date()
    name = args.week or last_week(today)
    try:
        week_days(name)
    except (AttributeError, ValueError):
        ap.error("--week must look like 2026-W52")
    path = folder() / f"{name}.json"
    try:
        with store.exclusive():
            old = store.load_json(path, None)
            if old and is_final(old):
                log(f"{name}: already written")
                return 0
            papers = store.load_papers()
            if not picks_of(papers, *week_days(name)):  # also before the first papers were scored
                log(f"{name}: no selected papers, no report")
                return 0
            client = client or llm_module.LLM(log=log)
            try:
                report = write_report(name, papers, client, log)
            except llm_module.StopRun as e:
                log(f"{name}: not written, will be tried again: {e}")
                return score.exit_code(e)
            except (llm_module.LLMError, BadOutput) as e:
                log(f"{name}: not written, will be tried again: {e}")
                return 1
            store.save_json(path, report)
            log(f"{name}: {len(report['picks'])} picks of {len(report['picks']) + len(report['others'])}, {sum(map(len, report['sections'].values()))} sentences, "
                f"{client.spent_now:.4f} USD")
            return 0
    except store.Busy as e:
        log(str(e))
        return 4


if __name__ == "__main__":
    sys.exit(main())
