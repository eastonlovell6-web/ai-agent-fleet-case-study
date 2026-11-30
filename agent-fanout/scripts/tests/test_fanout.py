import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import fanout


def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = fanout.main(list(argv))
    return code, json.loads(buf.getvalue())


def write_jsonl(path, rows):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class FanoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = str(self.dir / "ledger.db")
        self.scratch = str(self.dir / "scratch")

    def tearDown(self):
        self.tmp.cleanup()

    def init(self, n=6):
        items = self.dir / "items.jsonl"
        write_jsonl(items, [{"row_id": f"r{i}", "name": f"Person {i}"} for i in range(n)])
        return run("init", "--db", self.db, "--items", str(items))

    def assign(self, agents):
        return run("assign", "--db", self.db, "--scratch", self.scratch, "--agents", str(agents))

    def results(self, agent, rows):
        write_jsonl(Path(self.scratch) / agent / "results.jsonl", rows)

    def ingest(self, agent):
        return run("ingest", "--db", self.db, "--agent", agent)

    def test_init_rejects_missing_and_duplicate_ids(self):
        items = self.dir / "items.jsonl"
        write_jsonl(items, [{"row_id": "a"}, {"name": "no id"}])
        code, out = run("init", "--db", self.db, "--items", str(items))
        self.assertEqual(code, 1)
        self.assertIn("no 'row_id'", out["error"])
        write_jsonl(items, [{"row_id": "a"}, {"row_id": "a"}])
        code, out = run("init", "--db", str(self.dir / "b.db"), "--items", str(items))
        self.assertEqual(code, 1)
        self.assertIn("duplicate", out["error"])

    def test_init_twice_refused(self):
        self.init()
        code, out = self.init()
        self.assertEqual(code, 1)
        self.assertIn("already initialised", out["error"])

    def test_assign_gives_each_agent_a_private_folder_with_only_its_items(self):
        self.init(6)
        code, out = self.assign(3)
        self.assertEqual(code, 0)
        self.assertEqual(out["assigned"], 6)
        seen = []
        for a in out["agents"]:
            rows = [json.loads(line) for line in (Path(a["scratch"]) / "input.jsonl").read_text().splitlines()]
            self.assertEqual(len(rows), 2)
            seen += [r["row_id"] for r in rows]
            self.assertTrue((Path(a["scratch"]) / "results.jsonl").exists())
        self.assertEqual(sorted(seen), [f"r{i}" for i in range(6)])

    def test_more_agents_than_items(self):
        self.init(2)
        _, out = self.assign(5)
        self.assertEqual(len(out["agents"]), 2)

    def test_ingest_accepts_own_ids_and_rejects_others(self):
        self.init(4)
        _, out = self.assign(2)
        a1, a2 = out["agents"][0]["agent"], out["agents"][1]["agent"]
        # agent-01 owns r0, r1. It writes one of its own, one of agent-02's,
        # a positional index, a duplicate, and a row with no id.
        self.results(a1, [
            {"row_id": "r0", "email": "x@y.com"},
            {"row_id": "r2", "email": "stolen@y.com"},
            {"row_id": "1", "email": "index@y.com"},
            {"row_id": "r0", "email": "dup@y.com"},
            {"email": "noid@y.com"},
        ])
        code, out = self.ingest(a1)
        self.assertEqual(code, 0)
        self.assertEqual(out["accepted"], 1)
        reasons = sorted(r["reason"] for r in out["rejected"])
        self.assertEqual(len(reasons), 4)
        self.assertTrue(any(f"assigned to {a2}" in r for r in reasons))
        self.assertTrue(any("unknown id" in r for r in reasons))
        self.assertTrue(any("duplicate" in r for r in reasons))
        self.assertEqual(out["missing_ids"], ["r1"])
        # agent-02's item was not touched by agent-01's file
        _, status = run("status", "--db", self.db)
        self.assertEqual(status["agents"][a2], {"assigned": 2})

    def test_agent_cannot_restamp_id_agent_or_status(self):
        self.init(2)
        _, out = self.assign(1)
        a1 = out["agents"][0]["agent"]
        self.results(a1, [
            {"row_id": "r0", "email": "x@y.com", "_id": "r1", "_status": "done"},
            {"row_id": "r1", "error": "boom"},
        ])
        _, out = self.ingest(a1)
        self.assertEqual(out["accepted"], 1)
        self.assertTrue(any("reserved" in r["reason"] for r in out["rejected"]))
        export = self.dir / "out.jsonl"
        run("export", "--db", self.db, "--out", str(export))
        ids = [json.loads(l)["_id"] for l in export.read_text().splitlines()]
        self.assertEqual(sorted(ids), ["r0", "r1"])  # no doubled id

    def test_ingest_is_idempotent_for_checkpoints(self):
        self.init(2)
        _, out = self.assign(1)
        a = out["agents"][0]["agent"]
        self.results(a, [{"row_id": "r0", "v": 1}])
        self.assertEqual(self.ingest(a)[1]["accepted"], 1)
        self.results(a, [{"row_id": "r0", "v": 2}, {"row_id": "r1", "v": 3}])
        _, out = self.ingest(a)
        self.assertEqual(out["accepted"], 1)  # r0 kept from the first pass
        self.assertEqual(out["missing"], 0)
        export = self.dir / "out.jsonl"
        run("export", "--db", self.db, "--out", str(export))
        rows = {r["_id"]: r for r in map(json.loads, export.read_text().splitlines())}
        self.assertEqual(rows["r0"]["v"], 1)
        self.assertEqual(rows["r1"]["_agent"], a)

    def test_unknown_or_bad_agent(self):
        self.init(1)
        self.assertEqual(self.ingest("agent-99")[0], 1)
        self.assertEqual(self.ingest("../etc")[0], 1)

    def test_requeue_keeps_finished_work_and_reassigns_the_rest(self):
        self.init(4)
        _, out = self.assign(1)
        a = out["agents"][0]["agent"]
        self.results(a, [{"row_id": "r0"}, {"row_id": "r1", "error": "Error"}])
        self.ingest(a)
        _, out = run("requeue", "--db", self.db, "--agent", a)
        self.assertEqual(out["requeued"], 2)
        _, out = self.assign(2)
        self.assertEqual(out["assigned"], 2)
        self.assertNotIn(a, [x["agent"] for x in out["agents"]])
        _, out = run("requeue", "--db", self.db, "--agent", a, "--include-failed")
        self.assertEqual(out["requeued"], 1)

    def test_status_warns_on_uniform_errors(self):
        self.init(8)
        _, out = self.assign(1)
        a = out["agents"][0]["agent"]
        self.results(a, [{"row_id": f"r{i}", "error": "Error"} for i in range(7)] + [{"row_id": "r7", "email": "e"}])
        self.ingest(a)
        _, status = run("status", "--db", self.db)
        self.assertEqual(status["totals"], {"failed": 7, "done": 1})
        self.assertEqual(len(status["warnings"]), 1)
        self.assertIn("80%", status["warnings"][0]["why"])

    def test_status_warns_on_quota_errors_even_when_not_uniform(self):
        self.init(10)
        _, out = self.assign(1)
        a = out["agents"][0]["agent"]
        rows = [{"row_id": f"r{i}", "error": "Insufficient credits"} for i in range(5)]
        rows += [{"row_id": f"r{i}", "ok": 1} for i in range(5, 10)]
        self.results(a, rows)
        self.ingest(a)
        _, status = run("status", "--db", self.db)
        self.assertIn("credits", status["warnings"][0]["why"])

    def test_overlap_flags_shared_quotes(self):
        self.init(3)
        _, out = self.assign(3)
        names = [x["agent"] for x in out["agents"]]
        shared = [f"this is a long shared quote number {i}" for i in range(4)]
        self.results(names[0], [{"row_id": "r0", "quotes": shared + ["unique to r0 and quite long"]}])
        self.results(names[1], [{"row_id": "r1", "quotes": shared}])
        self.results(names[2], [{"row_id": "r2", "quotes": ["something else entirely, long enough", "short"]}])
        for n in names:
            self.ingest(n)
        _, out = run("overlap", "--db", self.db, "--field", "quotes")
        self.assertEqual(len(out["flagged"]), 1)
        self.assertEqual((out["flagged"][0]["a"], out["flagged"][0]["b"], out["flagged"][0]["shared"]), ("r0", "r1", 4))

    def test_overlap_nested_field_and_string(self):
        self.init(2)
        _, out = self.assign(2)
        names = [x["agent"] for x in out["agents"]]
        text = "Dr. Smith is attending booth 2504 on Saturday"
        self.results(names[0], [{"row_id": "r0", "post": {"text": text}}])
        self.results(names[1], [{"row_id": "r1", "post": {"text": "  " + text.upper()}}])
        for n in names:
            self.ingest(n)
        _, out = run("overlap", "--db", self.db, "--field", "post.text", "--min-shared", "1")
        self.assertEqual(len(out["flagged"]), 1)


if __name__ == "__main__":
    unittest.main()
