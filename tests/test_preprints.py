import json
import unittest
from datetime import date
from unittest import mock

from base import FIXTURES, OfflineTestCase, store

import fetch_preprints

CFG = {"tme_terms": ["tumor microenvironment"],
       "tracks": {"omics": {"groups": [["single-cell"]]},
                  "resistance": {"groups": [["immunotherapy"], ["resistan*"]]}}}
START, END = date(2026, 12, 1), date(2026, 12, 8)


def saved():
    return json.loads((FIXTURES / "epmc.json").read_text("utf-8"))


class QueryTest(OfflineTestCase):
    def test_europe_pmc_syntax(self):
        self.assertEqual(
            fetch_preprints.build_query(CFG, "resistance", START, END),
            'SRC:PPR AND (PUBLISHER:"bioRxiv" OR PUBLISHER:"medRxiv") AND FIRST_IDATE:[2026-12-01 TO 2026-12-08]'
            ' AND (TITLE_ABS:"tumor microenvironment") AND (TITLE_ABS:"immunotherapy") AND (TITLE_ABS:resistan*)')

    def test_wildcard_phrase_is_expanded(self):
        self.assertEqual(fetch_preprints.epmc_any(["a macrophage*"]),
                         'TITLE_ABS:"a macrophage" OR TITLE_ABS:"a macrophages"')

    def test_cursor_paging_and_error_reply(self):
        pages = [{"hitCount": 2, "nextCursorMark": "b", "resultList": {"result": [1]}},
                 {"hitCount": 2, "nextCursorMark": "c", "resultList": {"result": [2]}}]
        with mock.patch.object(fetch_preprints, "get_json", side_effect=pages) as get:
            self.assertEqual(fetch_preprints.search("q"), [1, 2])
        self.assertEqual([c.args[1]["cursorMark"] for c in get.call_args_list], ["*", "b"])
        self.assertEqual(get.call_args.args[1]["resultType"], "core")
        with mock.patch.object(fetch_preprints, "get_json", return_value={"errCode": 400}):
            self.assertRaises(RuntimeError, fetch_preprints.search, "q")


class ParseTest(OfflineTestCase):
    def test_saved_records(self):
        first, published, withdrawn = [fetch_preprints.parse(r) for r in saved()["resultList"]["result"]]
        paper, abstract = first
        self.assertEqual((paper["source"], paper["journal"], paper["types"], paper["pmid"]),
                         ("preprint", "bioRxiv", ["Preprint"], ""))
        self.assertEqual(paper["entered"], saved()["resultList"]["result"][0]["firstIndexDate"])
        self.assertTrue(paper["has_abstract"] and paper["authors"])
        self.assertEqual(abstract, "Background: Placeholder abstract 1 written for tests, with inline markup.")
        self.assertEqual(published[0]["published_ref"], "pmid:40850172")
        self.assertTrue(withdrawn[0]["retracted"])
        self.assertNotIn("retracted", paper)

    def test_other_server_or_no_doi_is_skipped(self):
        self.assertIsNone(fetch_preprints.parse({"doi": "10.1/x", "bookOrReportDetails": {"publisher": "SSRN"}}))
        self.assertIsNone(fetch_preprints.parse({"bookOrReportDetails": {"publisher": "medRxiv"}}))


class FetchTest(OfflineTestCase):
    def test_versions_collapse_and_second_run_adds_nothing(self):
        results = saved()["resultList"]["result"]
        newer = dict(results[0], id="PPR-v2", title="Revised title")
        papers, abstracts = {}, {}
        with mock.patch.object(fetch_preprints, "search", return_value=results + [newer]):
            first = fetch_preprints.fetch(CFG, START, END, papers, abstracts)
            second = fetch_preprints.fetch(CFG, START, END, papers, abstracts)
        self.assertEqual((first["count"], first["new"], second["new"], len(papers)), (3, 3, 0, 3))
        p = papers[results[0]["doi"].lower()]
        self.assertEqual((p["source"], p["tracks"]), ("preprint", ["omics", "resistance"]))
        self.assertIn(results[0]["doi"].lower(), abstracts)

    def test_stored_preprints_are_refreshed_by_doi(self):
        results = saved()["resultList"]["result"]
        doi = results[2]["doi"].lower()
        papers, abstracts = {}, {}
        store.merge(papers, {"doi": doi, "title": "Before", "source": "preprint", "entered": "2026-11-01"})
        queries = []

        def search(query):
            queries.append(query)
            return [results[2]] if query.startswith("SRC:PPR AND (DOI:") else []
        with mock.patch.object(fetch_preprints, "search", search):
            result = fetch_preprints.fetch(CFG, START, END, papers, abstracts)
        self.assertEqual(result, {"count": 0, "new": 0})
        self.assertEqual(queries[-1], f'SRC:PPR AND (DOI:"{doi}")')
        self.assertTrue(papers[doi]["retracted"])
        self.assertEqual(papers[doi]["entered"], "2026-11-01")


if __name__ == "__main__":
    unittest.main()
