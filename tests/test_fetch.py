import contextlib
import http.client
import io
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from unittest import mock

from base import FIXTURES, OfflineTestCase, store

import fetch_pubmed

STRUCTURED, NO_DOI, COLLECTIVE, NO_ABSTRACT = "43228454", "30610800", "43224076", "43201478"


def parsed():
    root = ET.parse(FIXTURES / "efetch.xml").getroot()
    return {paper["pmid"]: (paper, abstract) for paper, abstract in map(fetch_pubmed.parse, root)}


class ParseTest(OfflineTestCase):
    def test_structured_abstract(self):
        paper, abstract = parsed()[STRUCTURED]
        lines = abstract.split("\n")
        self.assertEqual([x.split(":")[0] for x in lines], ["BACKGROUND", "METHODS", "RESULTS", "CONCLUSIONS"])
        self.assertTrue(all(x.endswith("with inline markup kept.") for x in lines))
        self.assertTrue(paper["doi"].startswith("10."))
        self.assertEqual(paper["doi"], paper["doi"].lower())
        self.assertRegex(paper["entered"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(paper["title"] and paper["journal"] and paper["authors"] and paper["types"])

    def test_no_doi(self):
        paper, abstract = parsed()[NO_DOI]
        self.assertEqual(paper["doi"], "")
        self.assertEqual(store.key_for(paper), "pmid:" + NO_DOI)
        self.assertTrue(abstract)

    def test_collective_author(self):
        root = ET.parse(FIXTURES / "efetch.xml").getroot()
        article = next(a for a in root if a.findtext("MedlineCitation/PMID") == COLLECTIVE)
        name = " ".join(article.findtext("MedlineCitation/Article/AuthorList/Author/CollectiveName").split())
        self.assertIn(name, fetch_pubmed.parse(article)[0]["authors"])

    def test_no_abstract(self):
        self.assertEqual(parsed()[NO_ABSTRACT][1], "")


class QueryTest(OfflineTestCase):
    def test_build_query(self):
        cfg = {"tme_terms": ["tumor microenvironment", "TME"],
               "tracks": {"omics": {"groups": [["x", "y z"], ["resistan*"]]}}}
        self.assertEqual(fetch_pubmed.build_query(cfg, "omics"),
                         '("tumor microenvironment"[tiab] OR "TME"[tiab]) AND ("x"[tiab] OR "y z"[tiab])'
                         ' AND ("resistan*"[tiab])')

    def test_configured_terms_work_in_every_source(self):
        cfg = store.load_json(store.ROOT / "config" / "queries.json", None)
        for group in [cfg["tme_terms"], *(g for t in cfg["tracks"].values() for g in t["groups"])]:
            self.assertEqual(len(group), len(set(group)))
            for term in group:
                self.assertRegex(term, r"^[A-Za-z0-9][A-Za-z0-9 \-]+\*?$")  # a wildcard only at the end
                # PubMed needs four characters before a wildcard; Europe PMC turns "phrase*" into singular and plural
                self.assertTrue(not term.endswith("*") or len(term) > 4, term)

    def test_local_matching(self):
        self.assertTrue(fetch_pubmed.matches(["T cell*"], "CAR T-cells in mice"))
        self.assertTrue(fetch_pubmed.matches(["single-cell"], "A single cell atlas"))
        self.assertTrue(fetch_pubmed.matches(["metasta*"], "Metastatic spread"))
        self.assertFalse(fetch_pubmed.matches(["tumor*"], "Atumor"))
        self.assertFalse(fetch_pubmed.matches(["resistant"], "resistance"))
        cfg = store.load_json(store.ROOT / "config" / "queries.json", None)
        self.assertEqual(fetch_pubmed.match_tracks(cfg, "Immune checkpoint resistance, single-cell"),
                         ["omics", "resistance"])
        self.assertEqual(fetch_pubmed.match_tracks(cfg, "Immunotherapy only"), [])

    def test_search_reads_saved_response(self):
        raw = (FIXTURES / "esearch.json").read_bytes()
        with mock.patch.object(fetch_pubmed, "call", return_value=raw):
            ids = fetch_pubmed.search("q", date(2026, 12, 1), date(2026, 12, 2))
        self.assertEqual(sorted(ids), sorted([STRUCTURED, NO_DOI, COLLECTIVE, NO_ABSTRACT]))


class MainTest(OfflineTestCase):
    def run_main(self):
        def fake_call(endpoint, params):
            name = "esearch.json" if endpoint == "esearch.fcgi" else "efetch.xml"
            return (FIXTURES / name).read_bytes()
        out = io.StringIO()
        with mock.patch.object(fetch_pubmed, "call", fake_call), \
                mock.patch("sys.argv", ["fetch_pubmed.py", "--days", "7"]), contextlib.redirect_stdout(out):
            fetch_pubmed.main()
        return out.getvalue().strip().split("\n")[-1]

    def test_second_run_adds_nothing_and_keeps_data(self):
        self.assertIn("new 4, total 4, not parsed 0", self.run_main())
        papers, abstracts = store.load_papers(), store.load_abstracts()
        for paper in papers.values():
            self.assertEqual((paper["source"], paper["status"]), ("pubmed", "pending"))
        key = next(k for k, p in papers.items() if p["pmid"] == STRUCTURED)
        papers[key].update(status="scored", scores={"a": 1}, first_seen="2026-01-01")
        store.save_papers(papers)
        self.assertIn("new 0, total 4", self.run_main())
        again = store.load_papers()[key]
        self.assertEqual((again["status"], again["scores"], again["first_seen"]), ("scored", {"a": 1}, "2026-01-01"))
        self.assertEqual(store.load_abstracts(), abstracts)

    def test_empty_abstract_does_not_replace_cached_one(self):
        self.run_main()
        abstracts = store.load_abstracts()
        key = next(k for k, p in store.load_papers().items() if p["pmid"] == NO_ABSTRACT)
        abstracts[key] = "kept placeholder"
        store.save_abstracts(abstracts)
        self.run_main()
        self.assertEqual(store.load_abstracts()[key], "kept placeholder")


def article(pmid, doi="10.9/x", abstract="Placeholder abstract.", pmcid="", title="A title"):
    paper = {"pmid": pmid, "doi": doi, "pmcid": pmcid, "title": title, "journal": "J", "authors": ["A"],
             "types": ["Journal Article"], "entered": "2026-12-01"}
    return paper, abstract


class CallTest(OfflineTestCase):
    def test_retries_dropped_connections(self):
        for error in (http.client.RemoteDisconnected("x"), http.client.IncompleteRead(b""),
                      ConnectionResetError("x")):
            reply = mock.MagicMock()
            reply.__enter__.return_value.read.return_value = b"ok"
            with mock.patch("urllib.request.urlopen", side_effect=[error, reply]) as urlopen, \
                    mock.patch("time.sleep"):
                self.assertEqual(fetch_pubmed.call("esearch.fcgi", {}), b"ok", repr(error))
            self.assertEqual(urlopen.call_count, 2)

    def test_gives_up_after_five_attempts(self):
        with mock.patch("urllib.request.urlopen", side_effect=ConnectionResetError()) as urlopen, \
                mock.patch("time.sleep"):
            self.assertRaises(ConnectionResetError, fetch_pubmed.call, "esearch.fcgi", {})
        self.assertEqual(urlopen.call_count, 5)


class EfetchTest(OfflineTestCase):
    def efetch(self, asked, returned, raw=None):
        raw = raw or b"<PubmedArticleSet>" + b"<PubmedArticle/>" * returned + b"</PubmedArticleSet>"
        records = iter(article(str(i)) for i in range(returned))
        with mock.patch.object(fetch_pubmed, "call", return_value=raw), \
                mock.patch.object(fetch_pubmed, "parse", lambda node: next(records)):
            return fetch_pubmed.efetch([str(i) for i in range(asked)])

    def test_error_reply_fails(self):
        for raw in (b"<eFetchResult><ERROR>bad</ERROR></eFetchResult>",
                    b"<PubmedArticleSet><ERROR>bad</ERROR></PubmedArticleSet>", b"<html></html>"):
            self.assertRaises(RuntimeError, self.efetch, 1, 0, raw)

    def test_too_many_missing_fails(self):
        self.assertRaises(RuntimeError, self.efetch, 10, 7)    # 3 of 10
        self.assertRaises(RuntimeError, self.efetch, 100, 94)  # 6%
        self.assertEqual(len(self.efetch(10, 8)), 8)           # only 2 missing
        self.assertEqual(len(self.efetch(100, 95)), 95)        # exactly 5%


class UpkeepTest(OfflineTestCase):
    def test_second_pmid_with_same_doi_keeps_first_record_and_abstract(self):
        papers, abstracts = {}, {}
        fetch_pubmed.add(papers, abstracts, *article("1", abstract="first", title="First"), ["omics"])
        for _ in range(2):
            key, is_new = fetch_pubmed.add(papers, abstracts,
                                           *article("2", abstract="second", title="Second"), ["resistance"])
            self.assertEqual((key, is_new, len(papers)), ("10.9/x", False, 1))
            fetch_pubmed.add(papers, abstracts, *article("1", abstract="first", title="First"))
        p = papers["10.9/x"]
        self.assertEqual((p["pmid"], p["title"], p["tracks"]), ("1", "First", ["omics", "resistance"]))
        self.assertEqual(abstracts, {"10.9/x": "first"})

    def test_recent_records_without_abstract_or_pmcid_are_fetched_again(self):
        def record(pmid, **kw):
            return {**article(pmid, doi=f"10.9/{pmid}")[0], "source": "pubmed", "first_seen": "2026-12-20",
                    "has_abstract": True, "pmcid": "PMC1", **kw}
        papers = {f"10.9/{n}": record(n, **kw) for n, kw in (
            ("1", {"has_abstract": False}), ("2", {"pmcid": ""}), ("3", {}),
            ("4", {"pmcid": "", "first_seen": "2026-10-01"}), ("5", {"pmcid": "", "source": "crossref"}))}
        fresh = [article("1", "10.9/1"), article("2", "10.9/2", pmcid="PMC2")]
        abstracts = {}
        with mock.patch.object(fetch_pubmed, "efetch", return_value=fresh) as efetch:
            fetch_pubmed.complete_recent(papers, abstracts, date(2026, 12, 23))
        efetch.assert_called_once_with(["1", "2"])
        self.assertTrue(papers["10.9/1"]["has_abstract"])
        self.assertEqual(papers["10.9/2"]["pmcid"], "PMC2")
        self.assertEqual(abstracts["10.9/1"], "Placeholder abstract.")

    def test_crossref_record_is_upgraded_by_doi(self):
        cfg = store.load_json(store.ROOT / "config" / "queries.json", None)
        papers, abstracts = {}, {}
        store.merge(papers, {"doi": "10.9/x", "title": "Early", "source": "crossref"}, today="2026-12-01")
        found = [article("7", "10.9/X", "Single-cell study.", "PMC7", "Final"), article("8", "10.9/other")]
        with mock.patch.object(fetch_pubmed, "esearch_ids", return_value=["7", "8"]) as search, \
                mock.patch.object(fetch_pubmed, "efetch", return_value=found):
            self.assertEqual(fetch_pubmed.lookup_dois(cfg, papers, abstracts), 1)
        search.assert_called_once_with('"10.9/x"[aid]')
        self.assertEqual(list(papers), ["10.9/x"])
        p = papers["10.9/x"]
        self.assertEqual((p["source"], p["pmid"], p["pmcid"], p["title"], p["first_seen"], p["tracks"],
                          p["has_abstract"]),
                         ("pubmed", "7", "PMC7", "Final", "2026-12-01", ["omics"], True))

    def test_retraction_check(self):
        papers = {"a": {"pmid": "1"}, "b": {"pmid": "2"}, "c": {"pmid": ""}}
        with mock.patch.object(fetch_pubmed, "esearch_ids", return_value=["2"]) as search:
            fetch_pubmed.mark_retracted(papers)
        search.assert_called_once_with('"Retracted Publication"[pt] AND (1[uid] OR 2[uid])')
        self.assertEqual([p.get("retracted") for p in papers.values()], [None, True, None])



if __name__ == "__main__":
    unittest.main()
