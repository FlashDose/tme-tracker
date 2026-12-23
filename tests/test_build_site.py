import contextlib
import io
import unittest

from base import OfflineTestCase, store

import build_site


def paper(**kw):
    base = {"pmid": "1", "doi": "10.1/a", "pmcid": "", "title": "T", "journal": "J", "authors": ["A"],
            "types": ["Journal Article"], "entered": "2026-12-01", "tracks": ["omics"]}
    return {**base, **kw}


class BuildTest(OfflineTestCase):
    def build(self, papers):
        data = self.tmp / "in.json"
        store.save_json(data, papers)
        with contextlib.redirect_stdout(io.StringIO()):
            build_site.main(["--data", str(data), "--out", str(self.tmp / "out")])
        return (self.tmp / "out" / "index.html").read_text("utf-8")

    def test_titles_are_escaped(self):
        html = self.build({"10.1/a": paper(title='<script>alert(1)</script> & "q"', journal="<b>J</b>",
                                           authors=["<i>A</i>"], doi='10.1/a"><img>')})
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;q&quot;", html)
        for raw in ("<script>alert(1)", "<b>J</b>", "<i>A</i>", '"><img>'):
            self.assertNotIn(raw, html)

    def test_notices_are_hidden_and_reviews_marked(self):
        html = self.build({"a": paper(title="Shown review", types=["Review"]),
                           "b": paper(title="Hidden erratum", types=["Published Erratum"])})
        self.assertIn("Shown review", html)
        self.assertIn("data-r=1", html)
        self.assertNotIn("Hidden erratum", html)

    def test_missing_data_file_fails(self):
        with self.assertRaises(FileNotFoundError):
            build_site.main(["--data", str(self.tmp / "none.json"), "--out", str(self.tmp / "out")])


if __name__ == "__main__":
    unittest.main()
