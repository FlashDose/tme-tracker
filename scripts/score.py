"""Screen, score, summarise and translate the pending papers in data/papers.json.

Usage: python3 scripts/score.py [--limit N] [--keys a,b] [--workers 6] [--estimate]
       python3 scripts/score.py --rescore (--keys a,b | --all)

Rules and prompts come from config/scoring.md. Every finished step is saved at once,
so an interrupted run continues where it stopped without paying twice.
Exit code 3 means the key, the balance or the settings need attention, 4 that another
fetch or scoring process is running, 5 that a spending cap was reached or the service is
down. Stopping for the peak hours is normal and exits with 0.
"""
import argparse
import json
import re
import statistics
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import llm as llm_module
import material
import store
from llm import LLMError, StopRun

SCORING = store.ROOT / "config" / "scoring.md"
QUERIES = store.ROOT / "config" / "queries.json"
CRITERIA = ("human_functional", "new_finding", "reusable", "clinical")
PROMPTS = ("common", "relevance", "score", "summary", "check", "translate")
NUMBERS = ("rules_version", "select_threshold", "third_run_gap", "signature_penalty",
           "label_min_mean", "fulltext_max_chars")
TRANSLATED = ("title", "summary") + CRITERIA
SKIP_TYPES = {"Published Erratum", "Retraction Notice", "Retraction of Publication", "Comment"}
REVIEW_TYPES = {"Review", "Systematic Review", "Meta-Analysis"}
MAX_ATTEMPTS = 5
MAX_REASON = 400
MAX_TOKENS = {"relevance": 8000, "score": 16000, "summary": 2000, "check": 16000, "translate": 2500}
CHECK_ROUNDS = 2
CHECK_FAILURES = 3  # runs in which the check gave no usable answer; then the summary stays unchecked
TRANSLATION = ("title_zh", "summary_zh", "reasons_zh")
RESET_FIELDS = tuple(store.SCORE_FIELDS - {"status"}) + ("kind", "title_zh", "reasons_zh")
COPY_REWRITE, COPY_ERROR = 8, 12


class ConfigError(Exception):
    pass


class BadOutput(Exception):
    pass


def load_rules(path=None):
    """(numbers, prompts) from scoring.md; anything missing is an error."""
    text = (path or SCORING).read_text("utf-8")
    parts = re.split(r"^## +(.+?) *$", text, flags=re.M)
    sections = {parts[i]: parts[i + 1].strip() for i in range(1, len(parts), 2)}
    block = re.search(r"```json\s*(.*?)```", sections.get("数值规则", ""), re.S)
    if not block:
        raise ConfigError("scoring.md: no json block under '## 数值规则'")
    try:
        numbers = json.loads(block.group(1))
    except ValueError as e:
        raise ConfigError(f"scoring.md: bad json under '## 数值规则': {e}") from None
    for name in NUMBERS:
        value = numbers.get(name)
        wanted = str if name == "rules_version" else (int, float)
        if not isinstance(value, wanted) or isinstance(value, bool) or value == "":
            raise ConfigError(f"scoring.md: missing or wrong number '{name}'")
    prompts = {}
    for name in PROMPTS:
        prompts[name] = sections.get(f"Prompt: {name}", "")
        if not prompts[name]:
            raise ConfigError(f"scoring.md: missing section '## Prompt: {name}'")
    return numbers, prompts


def wrap(text):
    """Paper text between <paper> tags, with any such tag inside it removed."""
    return "<paper>\n" + re.sub(r"<\s*/?\s*paper\b[^<>]*>?", " ", text, flags=re.I) + "\n</paper>"


def paper_text(paper, text, basis):
    head = [f"Title: {paper.get('title', '')}",
            f"Publication types: {', '.join(paper.get('types') or []) or 'not stated'}"]
    if not text:
        head.append("Only the title is available.")
    else:
        head.append("Full text:" if basis == "fulltext" else "Abstract (the full text is not available):")
    return "\n".join(head + [text])


# ---- validation ----

def require(condition, message):
    if not condition:
        raise BadOutput(message)


def is_text(value, limit):
    """Usable text; half of a surrogate pair (valid JSON, but no character) could not be saved."""
    return (isinstance(value, str) and 0 < len(value.strip()) and len(value) <= limit
            and not re.search("[\ud800-\udfff]", value))


def not_copied(source, *reasons):
    require(all(longest_copy(r, source)[0] < COPY_ERROR for r in reasons), "a reason copies a sentence of the paper")


def check_relevance(data, tracks, source=""):
    require(isinstance(data.get("relevant"), bool), "relevant must be true or false")
    sections = data.get("sections")
    require(isinstance(sections, list) and all(isinstance(s, str) and s in tracks for s in sections),
            "sections must list known sections")
    require(bool(sections) == data["relevant"], "sections must be empty exactly when not relevant")
    require(data.get("kind") in ("original", "review", "other"), "unknown kind")
    require(data.get("confidence") in ("high", "medium", "low"), "confidence must be high, medium or low")
    require(is_text(data.get("reason"), MAX_REASON), "reason missing or too long")
    not_copied(source, data["reason"])
    out = {k: data[k] for k in ("relevant", "kind", "confidence", "reason")}
    out["sections"] = sorted(set(sections))
    return out


def check_score(data, source=""):
    out = {}
    for name in CRITERIA:
        item = data.get(name)
        require(isinstance(item, dict), f"{name} missing")
        score = item.get("score")
        require(type(score) is int and score in (0, 1, 2), f"{name} score must be 0, 1 or 2")
        require(is_text(item.get("reason"), MAX_REASON), f"{name} reason missing or too long")
        out[name] = {"score": score, "reason": item["reason"].strip()}
    require(isinstance(data.get("signature_only"), bool), "signature_only must be true or false")
    out["signature_only"] = data["signature_only"]
    not_copied(source, *(out[c]["reason"] for c in CRITERIA))
    return out


def check_summary(data):
    require(is_text(data.get("summary_en"), 1500), "summary_en missing or too long")
    return data["summary_en"].strip()


def check_check(data):
    mistakes = data.get("mistakes")
    require(isinstance(mistakes, list) and all(isinstance(m, dict) for m in mistakes), "mistakes must be a list")
    return bool(mistakes), check_summary(data)


def check_translation(data):
    for name in TRANSLATED:
        require(is_text(data.get(name), 1500), f"translation of {name} missing or too long")
    return {name: data[name].strip() for name in TRANSLATED}


def words(text):
    return re.findall(r"[a-z0-9]+(?:['’.\-][a-z0-9]+)*", text.lower())


def longest_copy(summary, source):
    """(length, words) of the longest run of consecutive words shared by both texts."""
    a, b = words(summary), words(source)
    best, end, previous = 0, 0, {}
    positions = {}
    for j, w in enumerate(b):
        positions.setdefault(w, []).append(j)
    for i, w in enumerate(a):
        current = {}
        for j in positions.get(w, ()):
            current[j] = previous.get(j - 1, 0) + 1
            if current[j] > best:
                best, end = current[j], i + 1
        previous = current
    return best, " ".join(a[end - best:end])


# ---- one paper ----

class Scorer:
    def __init__(self, llm, papers, abstracts, numbers, prompts, tracks, log=print):
        self.llm, self.papers, self.abstracts = llm, papers, abstracts
        self.numbers, self.prompts, self.tracks, self.log = numbers, prompts, tracks, log
        self.lock = threading.Lock()

    def save(self, key, drop=(), **fields):
        with self.lock:
            paper = self.papers[key]
            for name in drop:
                paper.pop(name, None)
            paper.update(fields)
            store.save_papers(self.papers)

    def ask(self, step, model, user, validate, thinking=False):
        """One validated answer; unusable output is asked for once more."""
        system = self.prompts["common"] + "\n\n" + self.prompts[step]
        for attempt in (1, 2):
            content = self.llm.chat(step, model, system, user, thinking, MAX_TOKENS[step])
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

    def finish(self, key, status, basis, model, **fields):
        self.save(key, drop=("error",), status=status, basis=basis, model=model,
                  rules_version=self.numbers["rules_version"],
                  scored_at=self.llm.clock().strftime("%Y-%m-%dT%H:%M:%SZ"), **fields)

    def process(self, key):
        try:
            self.llm.check()
            self.steps(key)
        except StopRun:
            pass  # recorded in llm.stopped; the paper keeps what is done
        except LLMError as e:
            if e.transient:
                self.log(f"{key}: {e}; left for the next run")
            else:
                self.fail(key, str(e))
        except BadOutput as e:
            self.fail(key, str(e))
        except Exception as e:  # one bad record must not end the run
            self.fail(key, f"unexpected {type(e).__name__}")

    def fail(self, key, message):
        attempts = (self.papers[key].get("error") or {}).get("attempts", 0) + 1
        self.log(f"{key}: error ({attempts}/{MAX_ATTEMPTS}): {message}")
        # A published paper stays published when only its later check or translation fails.
        status = "scored" if self.papers[key].get("status") == "scored" else "error"
        self.save(key, status=status, error={
            "message": message[:300], "attempts": attempts,
            "at": self.llm.clock().strftime("%Y-%m-%dT%H:%M:%SZ")})

    def steps(self, key):
        paper, limit = self.papers[key], self.numbers["fulltext_max_chars"]
        abstract = self.abstracts.get(key) or ""
        full = None  # (text, basis), fetched only when needed
        if not abstract:
            full = material.prepare(key, paper, self.abstracts, limit)
            if not full[0]:
                return  # nothing to read yet: stays pending, costs nothing

        # Partial results from other rules are not continued.
        started = paper.get("scores") or paper.get("relevance")
        if (paper.get("status") != "scored" and started
                and started.get("rules_version") != self.numbers["rules_version"]):
            self.save(key, drop=("scores", "relevance", "basis", "summary_en", "summary_checked",
                                 "check_failures", *TRANSLATION))

        relevance = paper.get("relevance")
        if not relevance:
            text, basis = (abstract, "abstract") if abstract else (full[0][:8000], full[1])
            source = paper_text(paper, text, basis)
            relevance = self.ask("relevance", self.llm.fast, wrap(source),
                                 lambda d: check_relevance(d, self.tracks, source), thinking=True)
            relevance["rules_version"] = self.numbers["rules_version"]
            kind = "review" if REVIEW_TYPES & set(paper.get("types") or []) else relevance["kind"]
            self.save(key, relevance=relevance, kind=kind)
        first_basis = "abstract" if abstract else full[1]
        if not relevance["relevant"]:
            return self.finish(key, "irrelevant", first_basis, self.llm.fast)
        if paper["kind"] != "original":
            return self.finish(key, "unscored", first_basis, self.llm.fast)

        full = full or material.prepare(key, paper, self.abstracts, limit)
        text, basis = full
        if paper.get("scores") and paper.get("basis") != basis:
            # Later steps must read what the first scoring run read.
            if not (paper.get("basis") == "abstract" and abstract):
                raise LLMError("the full text read by the first run is not available now", transient=True)
            text, basis = abstract, "abstract"
        source = paper_text(paper, text, basis)
        user = wrap(source)
        if paper.get("status") == "scored":  # an older pick that lacks its check or translation; the score stands
            self.write_up(key, user, source)
            return self.save(key, drop=("error",))

        runs = list((paper.get("scores") or {}).get("runs") or [])
        while len(runs) < 2 or (len(runs) == 2 and
                                abs(runs[0]["total"] - runs[1]["total"]) >= self.numbers["third_run_gap"]):
            run = self.ask("score", self.llm.strong, user, lambda d: check_score(d, source), thinking=True)
            total = sum(run[c]["score"] for c in CRITERIA)
            if run["signature_only"]:
                total = max(0, total - self.numbers["signature_penalty"])
            run.update(total=total, model=self.llm.strong,
                       at=self.llm.clock().strftime("%Y-%m-%dT%H:%M:%SZ"))
            runs.append(run)
            self.save(key, basis=basis, scores={"runs": runs, "rules_version": self.numbers["rules_version"]})

        totals = [r["total"] for r in runs]
        total = statistics.median(totals) if len(runs) > 2 else statistics.mean(totals)
        mean = {c: round(statistics.mean(r[c]["score"] for r in runs), 3) for c in CRITERIA}
        labels = [c for c in CRITERIA if mean[c] >= self.numbers["label_min_mean"]]
        selected = total >= self.numbers["select_threshold"] and (
            not store.is_preprint(paper) or bool({"human_functional", "new_finding"} & set(labels)))
        shown = min(range(len(runs)), key=lambda i: abs(runs[i]["total"] - total))
        self.save(key, scores={"runs": runs, "rules_version": self.numbers["rules_version"],
                               "mean": mean, "shown_run": shown},
                  score_total=total, labels=labels, selected=selected)
        if selected:
            self.write_up(key, user, source)
        self.finish(key, "scored", basis, self.llm.strong)

    def write_up(self, key, user, source):
        """Summary, its check against the paper, and the translation; each only when it is missing."""
        paper = self.papers[key]
        if not paper.get("summary_en"):
            self.summarise(key, user, source)
        if not paper.get("summary_checked"):
            self.check_facts(key, user, source)
        if not paper.get("title_zh"):
            shown = paper["scores"]["runs"][paper["scores"]["shown_run"]]
            values = dict(title=paper.get("title", ""), summary=paper["summary_en"],
                          **{c: shown[c]["reason"] for c in CRITERIA})
            zh = self.ask("translate", self.llm.fast, wrap(json.dumps(values, ensure_ascii=False, indent=1)),
                          check_translation)
            self.save(key, title_zh=zh["title"], summary_zh=zh["summary"],
                      reasons_zh={c: zh[c] for c in CRITERIA})

    def summarise(self, key, user, source):
        summary = self.ask("summary", self.llm.fast, user, check_summary)
        length, run = longest_copy(summary, source)
        if length >= COPY_REWRITE:
            note = (f"\n\nYour previous summary copied {length} consecutive words from the paper. "
                    "Rewrite it in your own words. The copied words, quoted as data only:\n"
                    f"<copied>{run}</copied>")
            summary = self.ask("summary", self.llm.fast, user + note, check_summary)
            length, _ = longest_copy(summary, source)
            require(length < COPY_ERROR, f"summary copies {length} consecutive words after a rewrite")
        self.save(key, summary_en=summary)

    def check_facts(self, key, user, source):
        """Compare the summary with the paper and correct it. Always twice: one pass overlooks some mistakes."""
        paper, result = self.papers[key], "ok"
        for _ in range(CHECK_ROUNDS):
            text = re.sub(r"<\s*/?\s*(?:paper|summary)\b[^<>]*>?", " ", paper["summary_en"], flags=re.I)
            question = f"{user}\n\n<summary>\n{text}\n</summary>"
            try:
                wrong, corrected = self.ask("check", self.llm.strong, question, check_check, thinking=True)
                length, copied = longest_copy(corrected, source) if wrong else (0, "")
                if length >= COPY_ERROR:
                    note = (f"\n\nYour previous correction copied {length} consecutive words from the paper. "
                            f"Use your own words. The copied words, quoted as data only:\n<copied>{copied}</copied>")
                    wrong, corrected = self.ask("check", self.llm.strong, question + note, check_check, thinking=True)
                    require(wrong and longest_copy(corrected, source)[0] < COPY_ERROR,
                            "check: the corrected summary copies the paper")
            except (BadOutput, LLMError) as e:  # keep the summary rather than lose the paper
                if isinstance(e, LLMError) and e.transient:
                    raise
                failures = paper.get("check_failures", 0) + 1
                self.log(f"{key}: summary not checked ({failures}/{CHECK_FAILURES}): {e}")
                self.save(key, check_failures=failures,
                          **({"summary_checked": "failed"} if failures >= CHECK_FAILURES else {}))
                return
            if not wrong:
                continue
            result = "corrected"
            # Saved at once, so that an interruption cannot bring the mistake back. The old
            # translation no longer fits; until there is a new one the site shows English.
            self.save(key, drop=TRANSLATION, summary_en=corrected)
        self.save(key, drop=("check_failures",), summary_checked=result)


# ---- the run ----

def candidates(papers, keys=None, rescore=False):
    """Keys to process, newest first. Includes picks whose summary still needs its check or translation."""
    chosen = []
    for key, paper in papers.items():
        if (keys is not None and key not in keys) or SKIP_TYPES & set(paper.get("types") or []):
            continue
        if paper.get("retracted") or store.is_duplicate(paper, papers):
            continue
        status = paper.get("status") or "pending"
        may_retry = (paper.get("error") or {}).get("attempts", 0) < MAX_ATTEMPTS
        retry = status == "error" and may_retry
        unfinished = (status == "scored" and paper.get("selected") and may_retry
                      and not (paper.get("summary_checked") and paper.get("title_zh")))
        if rescore or status == "pending" or retry or unfinished:
            chosen.append(key)
    chosen.sort(key=lambda k: (papers[k].get("first_seen") or "", papers[k].get("entered") or "", k), reverse=True)
    return chosen


def with_material(keys, papers, abstracts, limit):
    """Drop papers that have neither an abstract nor a PMCID; then apply --limit."""
    keys = [k for k in keys if abstracts.get(k) or papers[k].get("pmcid")]
    return keys if limit is None else keys[:limit]


def estimate(keys, papers, abstracts, numbers, prompts, client, workers, rescore=False, log=print):
    """Cost from the real length of each paper's text. Calls no model."""
    with ThreadPoolExecutor(workers) as pool:
        found = list(pool.map(
            lambda k: material.prepare(k, papers[k], abstracts, numbers["fulltext_max_chars"]), keys))
    priced = client.prices["models"]
    fast = client.fast if client.fast in priced else "deepseek-flash"
    strong = client.strong if client.strong in priced else "deepseek-flash"
    system = {s: len(prompts["common"] + prompts[s]) / 4 for s in PROMPTS if s != "common"}
    sizes = [(len(abstracts.get(k) or "") / 4 + 60, len(t) / 4 + 60,
              not rescore and papers[k].get("status") == "scored") for k, (t, _) in zip(keys, found) if t]

    def total(period, scored, third, selected):
        cost = 0.0
        for short, long, only_check in sizes:
            def one(model, step, tokens, out):
                return client._cost(model, period, 0, system[step] + tokens, out)
            finish = CHECK_ROUNDS * one(strong, "check", long + 150, 3300) + one(fast, "translate", 500, 600)
            if only_check:
                cost += finish
                continue
            cost += one(fast, "relevance", short, 400)
            cost += scored * (2 + third) * one(strong, "score", long, 2000)
            cost += scored * selected * (one(fast, "summary", long, 200) + finish)
        return cost

    full = sum(1 for _, basis in found if basis == "fulltext")
    log(f"待处理 {len(keys)} 篇，有材料 {len(sizes)} 篇（全文 {full}，仅摘要 {len(sizes) - full}）")
    log(f"材料共 {sum(len(t) for t, _ in found):,} 字符；模型 {fast} / {strong}")
    expected = total("off_peak", 0.7, 0.2, 0.4)
    log(f"预计费用（低谷价，不计缓存命中；假设 70% 打分、其中 20% 打第三次、40% 入选）：{expected:.3f} 美元"
        + (f"，平均每篇 {expected / len(sizes):.4f}" if sizes else ""))
    log(f"偏高估计（全部打分三次、入选并核对两轮）：{total('off_peak', 1, 1, 1):.3f} 美元；"
        f"历史累计花费 {client.total_cost():.4f} 美元")


def main(argv=None, client=None, log=print):
    ap = argparse.ArgumentParser(description="初筛、打分、总结和翻译待处理的论文。")
    ap.add_argument("--limit", type=int, help="最多处理多少篇")
    ap.add_argument("--keys", help="只处理这些论文（papers.json 的键，逗号分隔）")
    ap.add_argument("--workers", type=int, default=6, help="同时处理的篇数（默认 6）")
    ap.add_argument("--estimate", action="store_true", help="只估算费用，不调用模型")
    ap.add_argument("--waiting", action="store_true", help="只看有没有等待打分的论文：有则退出码 0，没有则 1")
    ap.add_argument("--rescore", action="store_true", help="重打分，须同时给 --keys 或 --all")
    ap.add_argument("--all", action="store_true", help="与 --rescore 一起用：全部重打")
    ap.add_argument("--ignore-peak", action="store_true",
                    help="高峰时段也调用（价格加倍）。只在用户明确要求时使用")
    args = ap.parse_args(argv)
    if args.rescore and not (args.keys or args.all):
        ap.error("--rescore 需要和 --keys 或 --all 一起用")
    if args.all and not args.rescore:
        ap.error("--all 只能和 --rescore 一起用")
    if args.workers < 1 or (args.limit is not None and args.limit < 0):
        ap.error("--workers 至少为 1，--limit 不能为负")

    if args.waiting:
        papers = store.load_papers()
        n = sum(bool(papers[k].get("has_abstract")) for k in candidates(papers))
        log(f"等待打分：{n} 篇")
        return 0 if n else 1
    if args.estimate:
        return run(args, client, log)
    try:
        with store.exclusive():
            return run(args, client, log)
    except store.Busy as e:
        log(str(e))
        return 4


def settle_news(papers):
    """News and editorials need no model; they have no abstract to read anyway."""
    changed = False
    for paper in papers.values():
        if store.is_news(paper) and paper.get("status") in ("pending", "error"):
            paper.update(kind="other", status="unscored")
            paper.pop("error", None)
            changed = True
    if changed:
        store.save_papers(papers)


def run(args, client, log):
    numbers, prompts = load_rules()
    tracks = set(store.load_json(QUERIES, None)["tracks"])
    client = client or llm_module.LLM(ignore_peak=args.ignore_peak, log=log)
    papers = store.load_papers()
    if not args.estimate:
        settle_news(papers)
    keys = None
    if args.keys:
        keys = {k.strip().lower() for k in args.keys.split(",") if k.strip()}
        for key in sorted(keys - set(papers)):
            log(f"没有这篇论文：{key}")
    chosen = candidates(papers, keys, args.rescore)
    abstracts = material.fill_abstracts(chosen, papers, log=log)
    chosen = with_material(chosen, papers, abstracts, args.limit)
    if args.estimate:
        estimate(chosen, papers, abstracts, numbers, prompts, client, args.workers, args.rescore, log)
        return 0

    scorer = Scorer(client, papers, abstracts, numbers, prompts, tracks, log)
    started = set()

    def work(key):
        try:
            client.check()
        except StopRun:
            return
        if args.rescore:  # reset only when a call can actually follow
            scorer.save(key, drop=RESET_FIELDS, status="pending")
        started.add(key)
        scorer.process(key)

    if chosen:
        with ThreadPoolExecutor(args.workers) as pool:
            list(pool.map(work, chosen))

    stop = client.stopped
    if stop:
        log(f"停止打分：{stop}。未处理的论文保持原状，下次运行继续。")
    finished = [k for k in started if papers[k].get("status") in ("scored", "irrelevant", "unscored")]
    counts = Counter(p.get("status") or "pending" for p in papers.values())
    log(f"处理完成 {len(finished)} 篇（本次开始处理 {len(started)} 篇，候选 {len(chosen)} 篇），"
        f"其中入选 {sum(1 for k in finished if papers[k]['status'] == 'scored' and papers[k].get('selected'))} 篇")
    log("各状态：" + "，".join(f"{k} {v}" for k, v in sorted(counts.items())))
    log(f"本次费用 {client.spent_now:.4f} 美元，累计 {client.total_cost():.4f} 美元"
        + (f"，平均每篇 {client.spent_now / len(finished):.4f} 美元" if finished else ""))
    return exit_code(stop)


def exit_code(stop):
    if not stop or stop.reason == "peak":
        return 0
    return 3 if stop.reason in ("auth", "balance", "config") else 5


if __name__ == "__main__":
    sys.exit(main())
