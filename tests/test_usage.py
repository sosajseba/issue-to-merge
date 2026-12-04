"""itm usage with made-up transcripts in a temporary folder: responses over
several lines, resumed sessions, subagents and lines that do not count. It
never reads the transcripts of the person running the tests."""
import datetime
import json
import os
import tempfile
import unittest

from issue_to_merge.commands.usage import Group, compact, percent, shares_line

from .helpers import run_itm, write

# The text of the responses: it never has to appear in the output.
PRIVATE = "PRIVATE-CONTENT"
BIG = "claude-big-x"
SMALL = "claude-small-x"
CWD_ALPHA = "C:\\example\\alpha"
CWD_BETA = "/srv/example/beta"


def usage(inp, written, read, out, **extra):
    data = {"input_tokens": inp, "cache_creation_input_tokens": written,
            "cache_read_input_tokens": read, "output_tokens": out}
    data.update(extra)
    return data


def response(mid, model, stamp, session, cwd, counters, line=1):
    """A transcript line of a response (Claude Code writes one per block)."""
    return json.dumps({
        "type": "assistant", "sessionId": session, "cwd": cwd, "timestamp": stamp,
        "uuid": "%s-%d" % (mid, line), "requestId": "req_" + mid,
        "message": {"id": mid, "model": model, "role": "assistant", "usage": counters,
                    "content": [{"type": "text", "text": PRIVATE}]},
    })


def build(base):
    """Two projects, three sessions and a subagent. What has to be counted:
    big: m1 + m4 + m5; small: m2 + m3."""
    alpha = os.path.join(base, "projects", "C--example-alpha")
    beta = os.path.join(base, "projects", "-srv-example-beta")
    d1, d2 = "2026-03-02T12:%02d:00.000Z", "2026-03-05T12:%02d:00.000Z"
    write(os.path.join(alpha, "s1.jsonl"), "\n".join([
        json.dumps({"type": "user", "sessionId": "s1", "message": {"role": "user", "content": '{"usage": 1} ' + PRIVATE}}),
        # m1 over three lines: the output grows and the last one counts.
        response("m1", BIG, d1 % 0, "s1", CWD_ALPHA, usage(10, 100, 1000, 5), 1),
        response("m1", BIG, d1 % 0, "s1", CWD_ALPHA, usage(10, 100, 1000, 40), 2),
        response("m1", BIG, d1 % 0, "s1", CWD_ALPHA, usage(10, 100, 1000, 90), 3),
        # m2: usage at zero and the data in iterations.
        response("m2", SMALL, d1 % 5, "s1", CWD_ALPHA,
                 usage(0, 0, 0, 0, iterations=[dict(usage(3, 0, 500, 7), type="message")])),
        response("m-synthetic", "<synthetic>", d1 % 6, "s1", CWD_ALPHA, usage(0, 0, 0, 0)),
        json.dumps({"type": "ai-title", "aiTitle": "Generated title", "sessionId": "s1"}),
        json.dumps({"type": "custom-title", "customTitle": "Test session", "sessionId": "s1"}),
    ]) + "\n" + '{"type": "assistant", "message": {"id": "m9"')  # a line half written
    write(os.path.join(alpha, "s1", "subagents", "agent-1.jsonl"),
          response("m3", SMALL, d1 % 10, "s1", CWD_ALPHA, usage(1, 50, 200, 4)) + "\n")
    # s2 resumes s1: it copies m1 and adds m4.
    write(os.path.join(alpha, "s2.jsonl"), "\n".join([
        response("m1", BIG, d1 % 0, "s2", CWD_ALPHA, usage(10, 100, 1000, 90), 3),
        response("m4", BIG, d2 % 0, "s2", CWD_ALPHA, usage(20, 0, 3000, 60)),
    ]) + "\n")
    write(os.path.join(beta, "s3.jsonl"), response("m5", BIG, d2 % 30, "s3", CWD_BETA, usage(5, 10, 400, 30)) + "\n")


def expected(calls, inp, written, read, out):
    return {"calls": calls, "input": inp, "cache_write": written, "cache_read": read,
            "output": out, "total": inp + written + read + out}


def plain(data):
    """The usual counters, without the model or what is computed from them."""
    return {k: v for k, v in data.items() if k not in ("model", "average_context", "subagents")}


class UsageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = os.path.join(self.tmp.name, "claude")
        build(self.base)
        self.saved = os.environ.get("CLAUDE_CONFIG_DIR")
        self.addCleanup(self._restore)
        self.use(self.base)

    def _restore(self):
        if self.saved is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = self.saved

    def use(self, folder):
        os.environ["CLAUDE_CONFIG_DIR"] = folder

    def itm(self, *args):
        code, out, err = run_itm("usage", *args)
        return code, out + err

    def json(self, *args):
        code, out, err = run_itm("usage", "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def models(self, data):
        return {m["model"]: plain(m) for m in data["models"]}

    def test_count(self):
        data = self.json("--all")
        self.assertEqual(self.models(data), {BIG: expected(3, 35, 110, 4400, 180), SMALL: expected(2, 4, 50, 700, 11)})
        self.assertEqual(plain(data["total"]), expected(5, 39, 160, 5100, 191))
        self.assertEqual((data["since"], data["until"]), ("2026-03-02", "2026-03-05"))
        self.assertEqual([(g["project"], g["total"]) for g in data["projects"]], [("alpha", 5045), ("beta", 445)])
        self.assertEqual(self.models(self.json("--since", "2026-03-05", "--until", "2026-03-05")),
                         {BIG: expected(2, 25, 10, 3400, 90)})
        self.assertEqual(self.models(self.json("--all", "--project", "BETA")), {BIG: expected(1, 5, 10, 400, 30)})

    def test_breakdowns(self):
        data = self.json("--all", "--by", "day")
        self.assertEqual([(g["day"], [m["model"] for m in g["models"]]) for g in data["groups"]],
                         [("2026-03-02", [BIG, SMALL]), ("2026-03-05", [BIG])])
        data = self.json("--all", "--by", "project")
        self.assertEqual([(g["project"], g["folder"]) for g in data["groups"]],
                         [("alpha", CWD_ALPHA), ("beta", CWD_BETA)])
        groups = self.json("--all", "--by", "session")["groups"]
        self.assertEqual([(g["session"], g["title"], g["project"]) for g in groups],
                         [("s1", "Test session", "alpha"), ("s2", "", "alpha"), ("s3", "", "beta")])
        # The subagent counts in its session, and the copy of m1 in the original one.
        self.assertEqual({m["model"]: m["calls"] for m in groups[0]["models"]}, {BIG: 1, SMALL: 2})
        # s1: m1 (1000), m2 (500) and m3 (200) read in 3 calls; s3: m5 (400) in one.
        self.assertEqual([(g["session"], g["average_context"]) for g in groups], [("s1", 567), ("s2", 3000), ("s3", 400)])
        self.assertEqual([(g["session"], g["subagents"]["calls"], g["subagents"]["total"]) for g in groups],
                         [("s1", 1, 255), ("s2", 0, 0), ("s3", 0, 0)])
        self.assertEqual({m["model"]: m["subagents"]["calls"] for m in groups[0]["models"]}, {BIG: 0, SMALL: 1})

    def test_average_context_and_subagents(self):
        data = self.json("--all")
        self.assertEqual(data["total"]["average_context"], 1020)
        self.assertEqual(data["total"]["subagents"], dict(expected(1, 1, 50, 200, 4), average_context=200))
        self.assertEqual({m["model"]: (m["average_context"], m["subagents"]["calls"]) for m in data["models"]},
                         {BIG: (1467, 0), SMALL: (350, 1)})
        self.assertEqual([(g["project"], g["subagents"]["calls"]) for g in data["projects"]], [("alpha", 1), ("beta", 0)])

    def test_text_output(self):
        code, out = self.itm("--all")
        self.assertEqual(code, 0, out)
        for part in ("Total", "4.4 K", BIG, "in every project", "Per project: alpha 92%, beta 8%"):
            self.assertIn(part, out)
        self.assertNotIn(PRIVATE, out)
        code, out = self.itm("--all", "--project", "beta")
        self.assertIn("of the project beta", out)
        self.assertNotIn("Per project", out)
        self.assertIn("Subagents: none in the period.", out)
        code, out = self.itm("--all", "--by", "session")
        self.assertIn("Test session", out)
        self.assertNotIn("Generated title", out)
        self.assertNotIn(PRIVATE, out)
        lines = out.splitlines()
        rows = [i for i, line in enumerate(lines) if line.strip().startswith("in subagents")]
        self.assertIn("Avg ctx", out)
        self.assertEqual(len(rows), 2, out)
        self.assertTrue(lines[rows[0] - 1].strip().startswith(SMALL), out)
        self.assertIn("Subagents: 1 of 5 calls and 255 tokens (5%% of the total), in %s." % SMALL, out)
        code, out = self.itm("--since", "2020-01-01", "--until", "2020-01-31")
        self.assertEqual(code, 0)
        self.assertIn("No usage from 2020-01-01 to 2020-01-31", out)

    def test_formats(self):
        self.assertEqual([compact(999), compact(1500), compact(999960), compact(2846700000)],
                         ["999", "1.5 K", "1.0 M", "2,846.7 M"])
        self.assertEqual([percent(5, 10), percent(1, 1000), percent(0, 10)], ["50%", "<1%", "0%"])
        projects = []
        for number, total in enumerate([60, 20, 10, 4, 3, 2, 1], 1):
            group = Group("p%d" % number)
            group.models = {BIG: [1, 0, 0, 0, total]}
            projects.append(group)
        names = {g.key: g.key for g in projects}
        long_line, short_line = shares_line(projects, names, 100), shares_line(projects[:6], names, 100)
        self.assertIn("p5 3%, and 2 more with 3%", long_line)
        self.assertIn("p6 2% (", short_line)
        self.assertNotIn("more", short_line)

    def test_default_period(self):
        recent = os.path.join(self.tmp.name, "recent")
        now = datetime.datetime.now(datetime.timezone.utc)
        write(os.path.join(recent, "projects", "-srv-example-gamma", "s4.jsonl"), "\n".join([
            response("n1", BIG, now.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "s4", "/srv/example/gamma", usage(1, 1, 1, 1)),
            response("n2", BIG, (now - datetime.timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "s4",
                     "/srv/example/gamma", usage(1, 1, 1, 1)),
        ]) + "\n")
        self.use(recent)
        self.assertEqual(self.json()["total"]["calls"], 1)
        self.assertEqual(self.json("--days", "11")["total"]["calls"], 2)

    def test_errors(self):
        code, out = self.itm("--since", "2026-13-01")
        self.assertNotEqual(code, 0)
        self.assertIn("invalid date", out)
        self.assertNotEqual(self.itm("--days", "0")[0], 0)
        self.assertNotEqual(self.itm("--days", "3", "--since", "2026-03-01")[0], 0)
        code, out = self.itm("--since", "2026-03-05", "--until", "2026-03-01")
        self.assertEqual(code, 1)
        self.assertIn("is after", out)
        self.use(os.path.join(self.tmp.name, "empty"))
        code, out = self.itm()
        self.assertEqual(code, 1)
        self.assertIn("There are no Claude Code transcripts", out)


if __name__ == "__main__":
    unittest.main()
