import json
import unittest
from unittest import mock

from base import OfflineTestCase, store

SCORED = {"status": "scored", "basis": "abstract", "scores": {"a": 2}, "labels": ["x"], "selected": True,
          "summary_en": "s", "summary_zh": "总结", "rules_version": "1", "model": "m"}


def rec(**kw):
    base = {"pmid": "1", "doi": "10.1/a", "pmcid": "", "title": "T", "journal": "J",
            "authors": ["A"], "types": ["Journal Article"], "entered": "2026-12-01", "tracks": ["omics"]}
    return {**base, **kw}


class KeyTest(OfflineTestCase):
    def test_key_for(self):
        self.assertEqual(store.key_for({"doi": "  https://doi.org/10.1/ABC "}), "10.1/abc")
        self.assertEqual(store.key_for({"doi": "http://dx.doi.org/10.1/x"}), "10.1/x")
        self.assertEqual(store.key_for({"doi": "", "pmid": "7"}), "pmid:7")
        self.assertRaises(ValueError, store.key_for, {"doi": ""})


class MergeTest(OfflineTestCase):
    def test_new_record_gets_defaults_and_input_is_untouched(self):
        papers, record = {}, rec(doi="https://doi.org/10.1/A")
        self.assertEqual(store.merge(papers, record, today="2026-12-01"), ("10.1/a", True))
        p = papers["10.1/a"]
        self.assertEqual((p["doi"], p["source"], p["status"], p["first_seen"]),
                         ("10.1/a", "pubmed", "pending", "2026-12-01"))
        self.assertEqual(record, rec(doi="https://doi.org/10.1/A"))

    def test_repeat_is_not_new(self):
        papers = {}
        store.merge(papers, rec(), today="2026-12-01")
        self.assertEqual(store.merge(papers, rec(), today="2026-12-05"), ("10.1/a", False))
        self.assertEqual(len(papers), 1)

    def test_score_fields_are_never_written_by_fetch(self):
        papers = {}
        store.merge(papers, rec(), today="2026-12-01")
        papers["10.1/a"].update(SCORED)
        attack = {f: "overwritten" for f in store.SCORE_FIELDS}
        store.merge(papers, rec(**attack))
        for field, value in SCORED.items():
            self.assertEqual(papers["10.1/a"][field], value, field)
        fresh = {}
        store.merge(fresh, rec(**attack))
        self.assertEqual(fresh["10.1/a"]["status"], "pending")
        self.assertFalse((store.SCORE_FIELDS - {"status"}) & set(fresh["10.1/a"]))

    def test_first_seen_never_changes(self):
        papers = {}
        store.merge(papers, rec(), today="2026-12-01")
        store.merge(papers, rec(first_seen="2020-01-01"), today="2026-12-09")
        self.assertEqual(papers["10.1/a"]["first_seen"], "2026-12-01")

    def test_empty_values_do_not_erase(self):
        papers = {}
        store.merge(papers, rec(pmcid="PMC1"))
        store.merge(papers, rec(pmcid="", title="", journal=None, authors=[]))
        p = papers["10.1/a"]
        self.assertEqual((p["pmcid"], p["title"], p["journal"], p["authors"]), ("PMC1", "T", "J", ["A"]))

    def test_tracks_union_sorted(self):
        papers = {}
        store.merge(papers, rec(tracks=["omics"]))
        store.merge(papers, rec(tracks=["immunotherapy", "omics"]))
        self.assertEqual(papers["10.1/a"]["tracks"], ["immunotherapy", "omics"])

    def test_doi_added_later_keeps_first_seen_scores_and_abstract(self):
        papers, abstracts = {}, {}
        store.merge(papers, rec(doi=""), today="2026-12-01")
        papers["pmid:1"].update(SCORED)
        abstracts["pmid:1"] = "placeholder"
        key = store.merge(papers, rec(), today="2026-12-09", abstracts=abstracts)
        self.assertEqual(key, ("10.1/a", False))
        self.assertEqual(list(papers), ["10.1/a"])
        self.assertEqual(abstracts, {"10.1/a": "placeholder"})
        p = papers["10.1/a"]
        self.assertEqual((p["first_seen"], p["doi"]), ("2026-12-01", "10.1/a"))
        for field, value in SCORED.items():
            self.assertEqual(p[field], value, field)

    def test_doi_and_pmid_entries_are_combined(self):
        for scored_key in ("10.1/a", "pmid:1"):
            papers = {
                "10.1/a": rec(pmid="", source="crossref", status="pending", first_seen="2026-12-05", tracks=["omics"]),
                "pmid:1": rec(doi="", pmcid="PMC1", status="pending", first_seen="2026-12-02", tracks=["immunotherapy"])}
            papers[scored_key].update(SCORED)
            abstracts = {"10.1/a": "", "pmid:1": "placeholder"}
            key, is_new = store.merge(papers, rec(), today="2026-12-09", abstracts=abstracts)
            self.assertEqual((key, is_new, list(papers)), ("10.1/a", False, ["10.1/a"]))
            p = papers[key]
            self.assertEqual((p["first_seen"], p["pmcid"], p["source"]), ("2026-12-02", "PMC1", "pubmed"))
            self.assertEqual(p["tracks"], ["immunotherapy", "omics"])
            self.assertEqual(p["scores"], SCORED["scores"])
            self.assertEqual(p["status"], "scored")
            self.assertEqual(abstracts, {"10.1/a": "placeholder"})

    def test_corrected_doi_does_not_duplicate(self):
        papers, abstracts = {}, {"10.1/a": "placeholder"}
        store.merge(papers, rec(), today="2026-12-01")
        papers["10.1/a"].update(SCORED)
        key = store.merge(papers, rec(doi="10.1/b"), today="2026-12-09", abstracts=abstracts)
        self.assertEqual(key, ("10.1/b", False))
        self.assertEqual(list(papers), ["10.1/b"])
        self.assertEqual(abstracts, {"10.1/b": "placeholder"})
        self.assertEqual((papers["10.1/b"]["first_seen"], papers["10.1/b"]["selected"]), ("2026-12-01", True))

    def test_record_without_doi_joins_the_entry_with_same_pmid(self):
        papers = {}
        store.merge(papers, rec())
        self.assertEqual(store.merge(papers, rec(doi="")), ("10.1/a", False))
        self.assertEqual(papers["10.1/a"]["doi"], "10.1/a")

    def test_low_priority_source_only_fills_gaps(self):
        for source in ("crossref", "preprint"):
            papers = {}
            store.merge(papers, rec(journal=""))
            store.merge(papers, rec(source=source, title="Other", journal="Filled", doi="10.1/A"))
            p = papers["10.1/a"]
            self.assertEqual((p["title"], p["journal"], p["source"]), ("T", "Filled", "pubmed"))

    def test_low_priority_source_cannot_change_the_doi(self):
        papers = {}
        store.merge(papers, rec())
        self.assertEqual(store.merge(papers, rec(doi="10.1/b", source="crossref")), ("10.1/a", False))

    def test_pubmed_overrides_low_priority(self):
        papers = {}
        store.merge(papers, rec(source="crossref", title="Early"), today="2026-12-01")
        store.merge(papers, rec(title="Final"))
        p = papers["10.1/a"]
        self.assertEqual((p["title"], p["source"], p["first_seen"]), ("Final", "pubmed", "2026-12-01"))


class FileTest(OfflineTestCase):
    def test_roundtrip_format(self):
        self.assertEqual((store.load_papers(), store.load_abstracts()), ({}, {}))
        store.save_abstracts({"b": "中", "a": "x"})
        self.assertEqual(store.ABSTRACTS.read_text("utf-8"), '{\n "a": "x",\n "b": "中"\n}\n')
        self.assertEqual(store.load_abstracts(), {"a": "x", "b": "中"})

    def test_old_records_get_source_and_status(self):
        store.save_json(store.PAPERS, {"10.1/a": {"doi": "10.1/a"}, "10.1/b": {"status": "scored"}})
        papers = store.load_papers()
        self.assertEqual((papers["10.1/a"]["source"], papers["10.1/a"]["status"]), ("pubmed", "pending"))
        self.assertEqual(papers["10.1/b"]["status"], "scored")

    def test_failed_write_keeps_old_file(self):
        store.save_papers({"a": {}})
        before = store.PAPERS.read_bytes()
        with mock.patch("pathlib.Path.replace", side_effect=OSError("disk full")):
            self.assertRaises(OSError, store.save_papers, {"b": {}})
        self.assertRaises(TypeError, store.save_papers, {"b": object()})
        self.assertEqual(store.PAPERS.read_bytes(), before)
        self.assertEqual([p.name for p in store.PAPERS.parent.iterdir()], ["papers.json"])
        self.assertEqual(json.loads(before), {"a": {}})


if __name__ == "__main__":
    unittest.main()
