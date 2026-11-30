from __future__ import annotations

import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fleet_lib import funnel

CFG = funnel.OutputCheck.from_dict({
    "branch": "pipeline-data", "dir": "data/weekly",
    "stages": [["candidates", "candidates"], ["qualified", "qualified"],
               ["enriched", "enriched"], ["contacts", "contacts"]],
    "output": "rows_written", "unit": "leads"})
HEADER = "run_utc,period,status,candidates,qualified,enriched,contacts,rows_written,notes\n"
SINCE = datetime(2026, 11, 30, 22, 40, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 2, 19, 30, tzinfo=timezone.utc)


def rows(*lines):
    return HEADER + "".join(l + "\n" for l in lines)


def find(text, reports=None, now=NOW):
    return funnel.output_findings("weekly", "Weekly pipeline", CFG, text,
                                  lambda r: (reports or {}).get(r), now, SINCE)


class ZeroOutputTests(unittest.TestCase):
    def test_no_runs_yet_is_quiet(self):
        self.assertEqual(find(None), [])
        self.assertEqual(find(HEADER), [])

    def test_output_found_is_quiet(self):
        self.assertEqual(find(rows("2026-12-02T14:40:00Z,w1,ok,40,5,5,9,7,")), [])

    def test_runs_before_since_or_older_than_a_week_are_ignored(self):
        self.assertEqual(find(rows("2026-11-30T20:00:00Z,w0,ok,0,0,0,0,0,")), [])
        old = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(find(rows("2026-12-02T14:40:00Z,w1,ok,0,0,0,0,0,"), now=old), [])

    def test_empty_input(self):
        f = find(rows("2026-12-02T14:40:00Z,w1,ok,0,0,0,0,0,"))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].key, "weekly:zero-output:w1")
        self.assertIn("the input for w1 was empty (0 candidates)", " ".join(f[0].lines))

    def test_names_the_first_stage_that_hit_zero(self):
        f = find(rows("2026-12-02T14:40:00Z,w1,ok,41,6,0,0,0,"), {"w1": {}})
        self.assertEqual(f[0].lines[1], "Why: 6 qualified, but 0 enriched.")
        self.assertEqual(f[0].lines[2],
                         "Funnel: 41 candidates → 6 qualified → 0 enriched → 0 contacts → 0 leads.")

    def test_all_stages_nonzero_but_nothing_written(self):
        f = find(rows("2026-12-02T14:40:00Z,w1,ok,40,5,5,4,0,dedupe dropped all"), {"w1": {"x": 1}})
        self.assertEqual(f[0].lines[1], "Why: 4 contacts, but no leads were written.")
        self.assertIn("Run notes: dedupe dropped all", f[0].lines)

    def test_lists_provider_problems_missing_tools_and_anomalies(self):
        rep = {"providers": {"email-finder": {"calls": 12, "errors": 12, "exhausted": 1},
                             "websearch": {"calls": 30, "errors": 0}},
               "tools_missing": ["ENRICHER"], "anomalies": ["enricher skipped: quota day"]}
        f = find(rows("2026-12-02T14:40:00Z,w1,ok,40,5,5,0,0,"), {"w1": rep})
        text = "\n".join(f[0].lines)
        self.assertIn("Why: 5 enriched, but 0 contacts.", text)
        self.assertIn("email-finder (errors 12, exhausted 1 of 12 calls)", text)
        self.assertNotIn("websearch", text)
        self.assertIn("Missing tools: ENRICHER", text)
        self.assertIn("Anomaly: enricher skipped", text)

    def test_failed_run_uses_its_note_and_notes_missing_report(self):
        f = find(rows("2026-12-02T14:05:00Z,w1,failed,,,,,,HTTP 403 Tunnel connection failed"))
        text = " ".join(f[0].lines)
        self.assertIn("failed: HTTP 403 Tunnel connection failed", text)
        self.assertIn("No run report found", text)

    def test_later_ok_row_for_same_period_supersedes_failure(self):
        text = rows("2026-12-02T14:05:00Z,w1,failed,,,,,,boom",
                    "2026-12-03T14:30:00Z,w1,ok,40,5,5,9,7,")
        self.assertEqual(find(text, now=datetime(2026, 12, 3, 19, 30, tzinfo=timezone.utc)), [])

    def test_each_period_gets_its_own_key(self):
        text = rows("2026-12-02T14:05:00Z,w1,ok,0,0,0,0,0,",
                    "2026-12-03T14:30:00Z,w2,ok,0,0,0,0,0,")
        keys = [f.key for f in find(text, now=datetime(2026, 12, 3, 19, 30, tzinfo=timezone.utc))]
        self.assertEqual(keys, ["weekly:zero-output:w1", "weekly:zero-output:w2"])


class DataBranchReaderTests(unittest.TestCase):
    def git(self, cwd, *args):
        subprocess.run(["git", "-C", str(cwd)] + list(args), check=True, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)

    def test_reads_runs_and_report_from_fetched_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            origin, clone = Path(tmp) / "origin", Path(tmp) / "clone"
            self.git(tmp, "init", "-q", "-b", "main", str(origin))
            self.git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                     "--allow-empty", "-m", "main")
            self.git(tmp, "clone", "-q", "--single-branch", str(origin), str(clone))
            # no data branch anywhere yet: a finding, not silence
            with self.assertRaises(RuntimeError):
                funnel.data_branch_reader(clone, CFG)
            self.git(origin, "checkout", "-q", "-b", CFG.branch)
            d = origin / CFG.dir / "reports"
            d.mkdir(parents=True)
            (d.parent / "runs.csv").write_text(HEADER)
            (d / "w1.json").write_text('{"anomalies": ["x"]}')
            self.git(origin, "add", "-A")
            self.git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "d")
            runs_text, load = funnel.data_branch_reader(clone, CFG)
            self.assertEqual(runs_text, HEADER)
            self.assertEqual(load("w1"), {"anomalies": ["x"]})
            self.assertIsNone(load("nope"))


if __name__ == "__main__":
    unittest.main()
