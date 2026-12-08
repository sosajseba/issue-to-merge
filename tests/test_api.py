"""itm api: fields, lists and typed values, pagination, and the writes it
refuses, against a fake GitHub."""
import json
import unittest

from issue_to_merge.base import ItmError
from issue_to_merge.commands.api import adds_revert, fields, refusal

from .fakegithub import BASE, FAKE_SECRET, GitHubCase


class FieldsTest(unittest.TestCase):
    def test_text_typed_and_lists(self):
        self.assertEqual(fields([("state=open", False), ("per=10", True), ("draft=false", True), ("n=10", False),
                                 ("labels[]=bug", False), ("labels[]=docs", False), ("empty[]", False)]),
                         {"state": "open", "per": 10, "draft": False, "n": "10", "labels": ["bug", "docs"],
                          "empty": []})

    def test_a_value_may_carry_an_equals_sign(self):
        self.assertEqual(fields([("q=a=b", False)]), {"q": "a=b"})

    def test_malformed_fields_are_refused(self):
        for pair in ("novalue", "=x", "[]=x"):
            with self.assertRaises(ItmError):
                fields([(pair, False)])

    def test_a_field_cannot_be_text_and_list(self):
        with self.assertRaises(ItmError):
            fields([("labels=bug", False), ("labels[]=docs", False)])
        with self.assertRaises(ItmError):
            fields([("labels[]=docs", False), ("labels=bug", False)])


class RefusalTest(unittest.TestCase):
    def test_reading_a_pull_request_merge_state_is_not_refused(self):
        self.assertIsNone(refusal("GET", "repos/o/r/pulls/1/merge"))

    def test_a_merge_goes_through_itm_merge(self):
        for path in ("repos/o/r/pulls/1/merge", "repos/o/r/pulls/1/merge/", "/repos/O/R/Pulls/1/MERGE",
                     "repos//o/r/pulls/1/merge", "repos/o/r/pulls/1/merge?x=1", "repos/o/r/merges"):
            self.assertIn("itm merge", refusal("PUT", path), path)

    def test_writes_outside_a_plain_repos_path_are_refused(self):
        for method, path in (("POST", "graphql"), ("POST", "repositories/1/pulls/1/merge"),
                             ("PUT", "https://api.github.com/repos/o/r/pulls/1/merge"),
                             ("POST", "repos/o/r/pulls/1/%6Derge"), ("POST", "repos/o/r/issues/../pulls/1/merge"),
                             ("POST", "repos/./o/r/labels"), ("PATCH", "user"), ("DELETE", "repos/o")):
            self.assertIn("plain path", refusal(method, path), path)

    def test_an_ordinary_write_is_not_refused(self):
        self.assertIsNone(refusal("POST", "repos/o/r/labels"))
        self.assertIsNone(refusal("PATCH", "repos/o/r/issues/3"))

    def test_contents_and_diffs_are_read_with_itm_read(self):
        for path in ("repos/o/r/contents/.env", "repos/o/r/contents", "repos/o/r/git/blobs/abc",
                     "repos/o/r/pulls/3/files", "repos/o/r/commits/abc1234", "repos/o/r/compare/main...x",
                     "https://api.github.com/repos/o/r/contents/.env?ref=main"):
            self.assertIn("itm read", refusal("GET", path), path)
        for path in ("repos/o/r/pulls/3", "repos/o/r/commits", "repos/o/r/commits/abc/check-runs", "user"):
            self.assertIsNone(refusal("GET", path), path)


class AddsRevertTest(unittest.TestCase):
    def test_a_whole_list_body_and_label_objects_are_checked(self):
        self.assertTrue(adds_revert("POST", "repos/o/r/issues/3/labels", ["docs", "Revert"]))
        self.assertTrue(adds_revert("PUT", "repos/o/r/issues/3/labels", {"labels": [{"name": "revert"}]}))
        self.assertTrue(adds_revert("PATCH", "repos/o/r/issues/3", {"labels": [{"name": "revert"}]}))
        self.assertFalse(adds_revert("POST", "repos/o/r/issues/3/labels", ["docs"]))
        self.assertFalse(adds_revert("PUT", "repos/o/r/rulesets/1", ["revert"]))


RULESET = {"name": "main", "target": "branch", "enforcement": "active",
           "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
           "rules": [{"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]}


class ApiCommandTest(GitHubCase):
    def test_input_sends_the_nested_body(self):
        self.routes[("POST", BASE + "/rulesets")] = (201, {"id": 7})
        code, out, err = self.itm("api", "repos/octo-org/demo/rulesets", "-X", "POST",
                                  "--input", self.body_file(json.dumps(RULESET), "ruleset.json"))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.gh_server.sent("POST")[0].json(), RULESET)
        self.assertEqual(json.loads(out), {"id": 7})

    def test_input_reads_the_standard_input(self):
        self.routes[("PUT", BASE + "/issues/3/labels")] = (200, [])
        code, _, err = self.itm("api", "repos/octo-org/demo/issues/3/labels", "-X", "PUT", "--input", "-",
                                stdin=json.dumps(["bug", "docs"]).encode("utf-8"))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.gh_server.sent("PUT")[0].json(), ["bug", "docs"])

    def test_input_with_fields_or_with_get_is_refused_before_the_network(self):
        body = self.body_file(json.dumps(RULESET), "ruleset.json")
        for args, expected in ((("-X", "POST", "-f", "name=x"), "-f or -F"), (("-X", "POST", "-F", "n=1"), "-f or -F"),
                               ((), "not in a GET"), (("-X", "GET",), "not in a GET")):
            code, _, err = self.itm("api", "repos/octo-org/demo/rulesets", "--input", body, *args)
            self.assertEqual(code, 1, args)
            self.assertIn(expected, err, args)
        self.assertEqual(self.gh_server.requests, [])

    def test_input_that_is_not_a_json_object_or_list_is_refused(self):
        for text in ("{not json", '"text"', "3"):
            code, _, err = self.itm("api", "repos/octo-org/demo/rulesets", "-X", "POST",
                                    "--input", self.body_file(text, "bad.json"))
            self.assertEqual(code, 1, text)
            self.assertIn("--input", err, text)
        self.assertEqual(self.gh_server.requests, [])

    def test_input_with_a_flagged_string_is_refused_naming_the_field_not_the_value(self):
        body = json.loads(json.dumps(RULESET))
        body["rules"][0]["parameters"]["note"] = "token " + FAKE_SECRET
        code, out, err = self.itm("api", "repos/octo-org/demo/rulesets", "-X", "POST",
                                  "--input", self.body_file(json.dumps(body), "ruleset.json"))
        self.assertEqual(code, 1)
        self.assertIn("rules[0].parameters.note", err)
        self.assertIn("credential", err)
        self.assertIn("does not pass the policy", err)
        self.assertNotIn(FAKE_SECRET, out + err)
        self.assertEqual(self.gh_server.requests, [])

    def test_input_with_a_local_path_in_a_key_is_refused_without_showing_it(self):
        local = str(self.root / "notes.txt")
        code, out, err = self.itm("api", "repos/octo-org/demo/rulesets", "-X", "POST",
                                  "--input", self.body_file(json.dumps({"rules": [{local: 1}]}), "ruleset.json"))
        self.assertEqual(code, 1)
        self.assertIn("key rules[0].(key #1)", err)
        self.assertNotIn(local, out + err)
        self.assertEqual(self.gh_server.requests, [])

    def test_input_cannot_add_the_revert_label(self):
        code, _, err = self.itm("api", "repos/octo-org/demo/issues/3/labels", "-X", "POST", "--input", "-",
                                stdin=b'["revert"]')
        self.assertEqual(code, 1)
        self.assertIn("revert", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_get_prints_json_and_sends_fields_as_parameters(self):
        self.routes[("GET", BASE + "/pulls")] = (200, [{"number": 1, "title": "ñandú"}])
        code, out, err = self.itm("api", "repos/octo-org/demo/pulls", "-f", "state=open")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [{"number": 1, "title": "ñandú"}])
        self.assertEqual(self.gh_server.requests[-1].query, {"state": ["open"]})

    def test_paginate_follows_the_next_link(self):
        page2 = self.gh_server.url + BASE + "/issues2"
        self.routes[("GET", BASE + "/issues")] = (200, [{"n": 1}], {"Link": '<%s>; rel="next"' % page2})
        self.routes[("GET", BASE + "/issues2")] = (200, [{"n": 2}])
        code, out, err = self.itm("api", "repos/octo-org/demo/issues", "--paginate")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), [{"n": 1}, {"n": 2}])

    def test_a_write_sends_a_json_body(self):
        self.routes[("POST", BASE + "/labels")] = (201, {"name": "docs"})
        code, _, err = self.itm("api", "repos/octo-org/demo/labels", "-X", "post", "-f", "name=docs",
                                "-F", "default=false")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.gh_server.sent("POST")[0].json(), {"name": "docs", "default": False})

    def test_the_merge_endpoint_is_refused_before_the_network(self):
        code, _, err = self.itm("api", "repos/octo-org/demo/pulls/4/merge", "-X", "PUT")
        self.assertEqual(code, 1)
        self.assertIn("itm merge", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_a_file_content_is_refused_before_the_network(self):
        code, _, err = self.itm("api", "repos/octo-org/demo/contents/.env")
        self.assertEqual(code, 1)
        self.assertIn("itm read", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_a_list_does_not_go_in_a_get(self):
        code, _, err = self.itm("api", "repos/octo-org/demo/issues", "-f", "labels[]=bug")
        self.assertEqual(code, 1)
        self.assertIn("A list", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_paginate_goes_only_with_get(self):
        code, _, err = self.itm("api", "repos/octo-org/demo/labels", "-X", "POST", "--paginate")
        self.assertEqual(code, 1)
        self.assertIn("--paginate", err)
        self.assertEqual(self.gh_server.requests, [])

    def test_a_github_error_is_an_error(self):
        code, _, err = self.itm("api", "repos/octo-org/demo/nothing")
        self.assertEqual(code, 1)
        self.assertIn("404", err)

    def test_an_answer_that_is_not_json_is_not_shown(self):
        self.routes[("GET", BASE + "/actions/jobs/1/logs")] = (200, b"2026-01-01T00:00:00Z secret log line")
        code, out, err = self.itm("api", "repos/octo-org/demo/actions/jobs/1/logs")
        self.assertEqual(code, 1)
        self.assertNotIn("secret log line", out + err)
