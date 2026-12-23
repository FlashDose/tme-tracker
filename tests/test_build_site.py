"""The website, built from invented papers."""
import contextlib
import csv
import io
import json
import re
import unittest
from html.parser import HTMLParser
from unittest import mock

from base import OfflineTestCase, store

import build_site
import score

EVIL = '<script>alert(1)</script> & "q"'


def paper(**kw):
    base = {"pmid": "1", "doi": "10.1/a", "pmcid": "", "title": "An invented title", "journal": "J", "authors": ["A"],
            "types": ["Journal Article"], "entered": "2026-12-01", "first_seen": "2026-12-02",
            "tracks": ["omics"], "source": "pubmed", "status": "pending"}
    return {**base, **kw}


def scored(total=5, selected=True, **kw):
    run = {c: {"score": 1, "reason": f"because of {c}"} for c in score.CRITERIA}
    run.update(total=total, signature_only=False, model="m")
    out = {"status": "scored", "kind": "original", "basis": "abstract", "selected": selected, "score_total": total,
           "labels": ["new_finding"], "rules_version": "2", "relevance": {"relevant": True, "sections": ["resistance"], "reason": "r"},
           "scores": {"runs": [run, run], "mean": {"human_functional": 1, "new_finding": 2, "reusable": 0.5, "clinical": 1.5}, "shown_run": 0}}
    if selected:
        out.update(summary_checked="ok", summary_en="A short summary.", summary_zh="中文总结。", title_zh="中文标题",
                   reasons_zh={c: "中文理由" for c in score.CRITERIA})
    return paper(**{**out, **kw})


def page_name(key):
    return build_site.slug(key) + ".html"


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.found, self.ids = [], set()
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.found += [attrs[a] for a in ("href", "src", "data-src") if attrs.get(a)]
        self.ids.add(attrs.get("id"))


class SiteCase(OfflineTestCase):
    def build(self, papers, sources=None):
        data = self.tmp / "in" / "papers.json"
        store.save_json(data, papers)
        store.save_json(data.with_name("sources.json"), sources or {})
        self.out = self.tmp / "out"
        with contextlib.redirect_stdout(io.StringIO()):
            build_site.main(["--data", str(data), "--out", str(self.out)])
        return self.page("index.html")

    def page(self, name):
        return (self.out / name).read_text("utf-8")

    def rows(self):
        return {r["t"]: r for r in json.loads(self.page("list.json"))}


class PageTest(SiteCase):
    def test_nothing_from_a_paper_is_read_as_html(self):
        p = scored(title=EVIL, journal=EVIL, authors=[EVIL], summary_en=EVIL, summary_zh=EVIL, title_zh=EVIL,
                   pmcid='P"><img>', doi='10.1/a"><img>', reasons_zh={c: EVIL for c in score.CRITERIA})
        p["scores"]["runs"][0]["clinical"]["reason"] = EVIL
        self.build({"10.1/a": p, "10.1/r": scored(title=EVIL, status="unscored", kind="review")})
        for file in self.out.rglob("*.html"):
            html = file.read_text("utf-8")
            self.assertNotIn("<script>alert", html, file)
            self.assertNotIn("<img", html, file)
            self.assertIn("default-src 'none'", html)
            self.assertIn('name="robots" content="noindex"', html)

    def test_home_shows_only_picks_grouped_by_the_day_they_were_first_seen(self):
        home = self.build({
            "10.1/a": scored(title="Pick five"), "10.1/b": scored(7, title="Pick seven", doi="10.1/b"),
            "10.1/c": scored(3, False, title="Left out", doi="10.1/c"), "10.1/d": paper(title="Still waiting", doi="10.1/d"),
            "10.1/e": scored(title="Older pick", doi="10.1/e", first_seen="2026-11-30", entered="2026-12-02"),
            "10.1/f": scored(title="Withdrawn pick", doi="10.1/f", retracted=True)})
        self.assertLess(home.index("Pick seven"), home.index("Pick five"))
        self.assertLess(home.index("Pick five"), home.index("Older pick"))
        for hidden in ("Left out", "Still waiting", "Withdrawn pick"):
            self.assertNotIn(hidden, home)
        self.assertIn("2 selected from 5 new papers; 1 not scored yet", home)
        self.assertIn("2026年12月2日 周三", home)

    def test_empty_site(self):
        self.assertIn("No papers have been selected yet", self.build({}))

    def test_missing_data_file_fails(self):
        with self.assertRaises(FileNotFoundError):
            build_site.main(["--data", str(self.tmp / "none.json"), "--out", str(self.tmp / "out")])

    def test_all_links_inside_the_site_work(self):
        self.build({"10.1/a": scored(), "10.1/p": scored(doi="10.1/p", source="preprint", preprint_of="10.1/a"),
                    "10.1/r": paper(doi="10.1/r", status="unscored", kind="review"),
                    "10.1/half": scored(title="Half done", doi="10.1/half", status="pending")})
        self.assertNotIn("Half done", self.page("index.html") + self.page("feed.xml"))  # stopped before its summary
        for file in self.out.rglob("*.html"):
            page = Links(file.read_text("utf-8"))
            for link in page.found:
                if link.startswith("#"):
                    self.assertIn(link[1:], page.ids)
                elif not link.startswith("https://"):
                    self.assertTrue((file.parent / link.split("?")[0]).exists(), f"{file.name}: {link}")

    def test_pages_of_removed_papers_disappear(self):
        self.build({"10.1/a": scored()})
        self.build({"10.1/b": scored(doi="10.1/b")})
        self.assertEqual([f.name for f in (self.out / "p").iterdir()], [page_name("10.1/b")])


class ListTest(SiteCase):
    def test_states_reasons_and_hidden_types(self):
        self.build({
            "a": scored(title="selected"), "b": scored(3, False, title="not_selected", doi="10.1/b"),
            "c": paper(title="irrelevant", status="irrelevant", relevance={"sections": [], "reason": "a liver paper"}),
            "d": paper(title="review", status="unscored", kind="review"), "e": paper(title="other", status="unscored", kind="other"),
            "f": paper(title="waiting"), "g": paper(title="erratum", types=["Published Erratum"]),
            "h": paper(title="error", status="error", error={"message": "x"})})
        rows = self.rows()
        self.assertEqual({t: r["k"] for t, r in rows.items()},
                         {**{k: k for k in ("selected", "not_selected", "irrelevant", "review", "other", "waiting")}, "error": "waiting"})
        self.assertEqual((rows["irrelevant"]["r"], rows["irrelevant"]["s"], rows["waiting"]["s"]), ("a liver paper", [], ["omics"]))
        self.assertEqual((rows["not_selected"]["n"], rows["not_selected"]["u"]), (3, "p/" + page_name("b")))
        self.assertIn("review", self.page("reviews.html"))
        self.assertNotIn("waiting", self.page("reviews.html"))

    def test_preprint_and_published_version_count_once_and_link_to_each_other(self):
        home = self.build({"10.1/a": scored(title="Published", published_as=None),
                           "10.1101/p": scored(title="Preprint twin", doi="10.1101/p", source="preprint", preprint_of="10.1/a")})
        self.assertNotIn("Preprint twin", home)
        self.assertEqual(set(self.rows()), {"Published"})
        twin = self.page("p/" + page_name("10.1101/p"))
        self.assertIn(f'href="{page_name("10.1/a")}"', twin)
        self.assertIn("not peer reviewed", twin)

    def test_retracted_papers_are_marked(self):
        self.build({"10.1/a": scored(title="Bad", retracted=True)})
        self.assertIn("retracted", self.rows()["Bad"]["f"])
        self.assertIn("has been retracted", self.page("p/" + page_name("10.1/a")))


class DetailTest(SiteCase):
    def test_reasons_in_both_languages_and_scores(self):
        self.build({"10.1/a": scored(pmcid="PMC7")})
        html = self.page("p/" + page_name("10.1/a"))
        for expected in ("because of clinical", "中文理由", "Why it was selected", "<strong>5 / 8</strong>", "0.5 / 2",
                         "https://doi.org/10.1/a", "https://pmc.ncbi.nlm.nih.gov/articles/PMC7/", "from the abstract only"):
            self.assertIn(expected, html)
        self.assertEqual(len(re.findall('<i class="h">', html)), 2)  # 0.5 and 1.5

    def test_why_not(self):
        low, preprint = scored(3, False), scored(5, False, doi="10.1101/p", source="preprint")
        low["scores"]["runs"][0]["signature_only"] = True
        self.build({"10.1/a": low, "10.1101/p": preprint})
        self.assertIn("below 4", self.page("p/" + page_name("10.1/a")))
        self.assertIn("2 points were taken off", self.page("p/" + page_name("10.1/a")))
        self.assertIn("a preprint also needs", self.page("p/" + page_name("10.1101/p")))


class StatusTest(SiteCase):
    def test_update_time_and_sources_that_failed(self):
        home = self.build({}, {"pubmed": {"ok": True, "last_success": "2026-12-23T11:30:00+00:00"},
                               "crossref": {"ok": False, "last_success": "2026-12-20T11:30:00+00:00"},
                               "preprint": {"ok": False, "last_success": ""}})
        self.assertIn("2026-12-23 11:30 UTC", home)
        self.assertIn("Crossref could not be updated; its papers are complete up to 2026-12-20.", home)
        self.assertIn("bioRxiv / medRxiv could not be updated.", home)

    def write(self, name, rows):
        with open(self.tmp / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    def test_measured_quality(self):
        papers = {str(i): scored(selected=i < 20 or 25 <= i < 35) for i in range(50)}
        self.write("reference_ai.csv", [{"key": str(i), "split": "test", "selected": "yes" if i < 25 else "no"} for i in range(50)]
                   + [{"key": "0", "split": "tune", "selected": "no"}])
        text = " ".join(en for en, _ in build_site.quality(papers, self.tmp))
        self.assertIn("35 of 50 decisions (70%, kappa 0.40)", text)  # the example in eval/test_eval.R
        self.assertIn("Coverage: not measured yet", text)
        self.assertIn("human reader: not measured yet", text)
        self.write("recall_test.csv", [{"found": "1"}] * 27 + [{"found": "0"}] * 3)
        self.write("labels_user.csv", [{"key": "1", "select_yes_no": "Yes "}, {"key": "2", "select_yes_no": ""}])
        text = " ".join(en for en, _ in build_site.quality(papers, self.tmp))
        self.assertIn("27 of 30 benchmark papers (90%)", text)
        self.assertIn("human reader: 1 of 1", text)

    def test_unchecked_summaries_say_so(self):
        self.build({"10.1/a": scored(), "10.1/b": scored(summary_checked=None), "10.1/c": scored(summary_checked="failed"),
                    "10.1/d": scored(summary_checked="corrected")})
        shown = ["has not been checked against" in self.page("p/" + page_name(k)) for k in ("10.1/a", "10.1/b", "10.1/c", "10.1/d")]
        self.assertEqual(shown, [False, True, True, False])

    def test_similar_dois_get_their_own_pages(self):
        self.build({"10.1/a-b": scored(), "10.1/a.b": scored()})
        self.assertEqual(len(list((self.out / "p").iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
