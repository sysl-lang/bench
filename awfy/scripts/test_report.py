"""Tests for report.py's render step; run: python3 -I test_report.py

Fixtures are cut from the committed full results JSON, so a run that timed only some languages
is checked against the shape the harness really writes.
"""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(HERE, "report.py")
FULL = os.path.join(HERE, "..", "results", "2026-11-22T1557Z.json")


def load():
    with open(FULL) as f:
        return json.load(f)


def drop(doc, lang):
    doc = copy.deepcopy(doc)
    doc["languages"] = [l for l in doc["languages"] if l != lang]
    for runs in doc["runs"].values():
        runs.pop(lang, None)
    doc["builds"].pop(lang, None)
    return doc


def render(doc):
    with tempfile.TemporaryDirectory() as d:
        src, md, html = (os.path.join(d, n) for n in ("in.json", "o.md", "o.html"))
        with open(src, "w") as f:
            json.dump(doc, f)
        r = subprocess.run([sys.executable, "-I", REPORT, "render", src, md, html], capture_output=True, text=True)
        with open(md) as f:
            m = f.read() if r.returncode == 0 else ""
        with open(html) as f:
            h = f.read() if r.returncode == 0 else ""
        return r, m, h


class Render(unittest.TestCase):
    def test_full_run_has_ratios(self):
        r, md, html = render(load())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("geometric mean over 14 benchmarks", md)
        self.assertIn("<svg", html)

    def test_sysl_only_run_exits_zero_and_prints_times(self):
        r, md, html = render(drop(load(), "cpp"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No C++ timings", md)
        self.assertIn("| Richards |", md)
        self.assertIn("No C++ timings", html)
        self.assertNotIn("<svg", html)
        self.assertIn("no C++ timings", r.stdout)

    def test_sysl_only_run_with_no_extra_columns(self):
        doc = load()
        for l in [l for l in doc["languages"] if l not in ("sysl",)]:
            doc = drop(doc, l)
        self.assertEqual(doc["languages"], ["sysl"])
        r, md, _ = render(doc)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("C++ build", md)

    def test_extra_columns_without_cpp_are_skipped(self):
        r, md, _ = render(drop(load(), "cpp"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Zig and C++", md)

    def test_one_benchmark_missing_cpp_keeps_the_rest(self):
        doc = load()
        first = next(iter(doc["runs"]))
        doc["runs"][first].pop("cpp")
        r, md, _ = render(doc)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("geometric mean over 13 benchmarks", md)
        self.assertIn(f"| {first} |", md)


if __name__ == "__main__":
    unittest.main()
