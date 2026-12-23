"""Benchmark and evaluation helpers. Titles are invented."""
import csv
import unittest
from datetime import date
from unittest import mock

from base import ROOT, OfflineTestCase, store

import check_recall
import fetch_pubmed
import llm
import make_gold
import score_eval
from llm_fakes import client
from test_score import ABSTRACT, Model

CFG = store.load_json(ROOT / "config" / "queries.json", None)


def candidates(n, track="omics", answer="yes"):
    return [{"order": str(i), "pmid": str(i), "doi": "", "title": f"t{i}", "journal": "", "year": "2025",
             "eligible_yes_no": answer, "track": track} for i in range(n)]


class GoldTest(unittest.TestCase):
    def test_split_is_fixed_and_covers_both_tracks(self):
        rows = candidates(50) + [dict(r, pmid=f"9{r['pmid']}") for r in candidates(30, "resistance")]
        a, b = make_gold.split(rows), make_gold.split(list(reversed(rows)))
        self.assertEqual({r["pmid"]: r["split"] for r in a}, {r["pmid"]: r["split"] for r in b})
        test = [r for r in a if r["split"] == "test"]
        self.assertEqual((len(a), len({r["pmid"] for r in a}), len(test)), (80, 80, 30))
        self.assertIn(sum(r["track"] == "resistance" for r in test), (11, 12))  # 30/80 of 30

    def test_bad_answers_are_reported_with_their_row(self):
        for change in ({"eligible_yes_no": "maybe"}, {"track": "tumour"}):
            with self.assertRaisesRegex(SystemExit, "row 0"):
                make_gold.eligible([dict(candidates(1)[0], **change)])
        self.assertEqual(make_gold.eligible(candidates(2, track="", answer="no") + candidates(1, "", "")), [])


class RecallTest(OfflineTestCase):
    def test_hits_misses_and_reasons(self):
        gold = [dict(pmid=p, track=t, title=f"title {p}") for p, t in
                (("1", "resistance"), ("2", "omics"), ("3", "omics"), ("4", "resistance"), ("5", "omics"))]
        queries = []

        def ids(query):
            queries.append(query)
            return ["1", "2"] if "immunotherap*" in query else ["2"]
        def article(pmid, title, abstract=""):
            return (f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article><ArticleTitle>{title}</ArticleTitle>"
                    f"<Abstract><AbstractText>{abstract}</AbstractText></Abstract></Article></MedlineCitation>"
                    "<PubmedData><History/></PubmedData></PubmedArticle>")
        xml = ("<PubmedArticleSet>" + article(3, "A single-cell atlas", "of nothing in particular")
               + article(4, "Tumor microenvironment and immunotherapy") + "</PubmedArticleSet>").encode()
        with mock.patch.object(fetch_pubmed, "esearch_ids", ids), \
                mock.patch.object(fetch_pubmed, "call", return_value=xml):
            rows = check_recall.check(CFG, gold)
        self.assertEqual([r["found"] for r in rows], [1, 1, 0, 0, 0])
        self.assertEqual(rows[1]["found_in"], "resistance+omics")
        self.assertEqual(rows[2]["why_missed"], "TME term")
        self.assertEqual(rows[3]["why_missed"], "no abstract in PubMed; resistance: " + "/".join(CFG["tracks"]["resistance"]["groups"][1]))
        self.assertEqual(rows[4]["why_missed"], "not in PubMed")
        self.assertTrue(all("1[uid] OR 2[uid]" in q and q.startswith("(") for q in queries))

    def test_daily_volume_counts_shared_papers_once(self):
        with mock.patch.object(fetch_pubmed, "search",
                               lambda q, a, b: [str(i) for i in range(60)] if "immunotherap*" in q else ["1", "x"]):
            volume = check_recall.daily_volume(CFG, date(2026, 12, 23))
        self.assertAlmostEqual(volume["any"], 61 / 30)


class DecisionTest(unittest.TestCase):
    def test_undecided_papers_stay_blank(self):
        sample = [{"key": k, "split": "test"} for k in "abcd"]
        papers = {"a": {"status": "scored", "selected": True, "score_total": 5, "rules_version": "2"},
                  "b": {"status": "irrelevant"}, "c": {"status": "pending", "score_total": 4}}
        rows = score_eval.decisions(sample, papers)
        self.assertEqual([r["selected"] for r in rows], ["yes", "no", "", ""])
        self.assertEqual(rows[2]["total"], "")


class ScoreEvalTest(OfflineTestCase):
    SAMPLE = [{"key": "10.1/a", "split": "tune", "title": "t"}]

    def setUp(self):
        super().setUp()
        store.save_papers({"10.1/a": {"doi": "10.1/a", "title": "t", "types": ["Journal Article"], "status": "scored",
                                      "selected": False, "score_total": 1, "relevance": {"relevant": False}}})
        self.before = store.PAPERS.read_bytes()
        store.save_abstracts({"10.1/a": ABSTRACT})
        store.save_json(llm.usage_path(), {"records": []})

    def test_scores_afresh_and_leaves_the_site_data_alone(self):
        c = client(Model())
        rows = score_eval.run(self.SAMPLE, c, log=lambda *a: None)
        self.assertEqual((rows[0]["selected"], rows[0]["total"]), ("yes", 5))
        self.assertEqual(len(c.transport.requests), 3)  # relevance and two scores, no summary
        self.assertEqual(store.PAPERS.read_bytes(), self.before)

    def test_file_is_written_only_after_a_complete_run(self):
        folder = store.PAPERS.parent
        with open(folder / "sample.csv", "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([["key", "split", "title"], ["10.1/a", "tune", "t"]])
        out = folder / "model_decisions.csv"
        with mock.patch.object(score_eval, "EVAL", folder):
            for answer in ((402, b""), (400, b"")):  # the whole run stops; only this paper fails
                code = score_eval.main(client(Model(relevance=[answer])), log=lambda *a: None)
                self.assertEqual((code, out.exists()), (1, False))
            code = score_eval.main(client(Model()), log=lambda *a: None)
            self.assertEqual((code, out.read_text("utf-8").splitlines()[1]), (0, "10.1/a,tune,yes,5,3"))


if __name__ == "__main__":
    unittest.main()
