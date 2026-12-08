"""The permission settings of a manual session: what `itm init` writes for
Claude Code (.claude/settings.json), that a second run keeps the person's
entries, that the deny and ask lists catch the requests they must, and what
`itm doctor` flags."""
import io
import json
import os
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from issue_to_merge import agents
from issue_to_merge.commands import doctor, init

from .helpers import run_itm, write

HOME = "/home/dev"


def _bash_rule(pattern, command):
    """Claude Code's Bash rule: `*` is any text, the legacy `:*` suffix is
    any continuation, and the rule covers the whole command."""
    if pattern.endswith(":*"):
        pattern = pattern[:-2] + "*"
    regex = "".join(".*" if char == "*" else re.escape(char) for char in pattern)
    return re.fullmatch(regex, command, re.S) is not None


def _path_rule(pattern, path):
    """Claude Code's Read/Edit rule, gitignore style: `**/` is any number of
    folders, `*` does not cross a /, `~/` is the home folder and `./` the
    work folder (paths here are already relative to it)."""
    if pattern.startswith("~/"):
        pattern = HOME + pattern[1:]
    elif pattern.startswith("./"):
        pattern = pattern[2:]
    regex, index = "", 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            regex += "(.*/)?"
            index += 3
        elif pattern.startswith("**", index):
            regex += ".*"
            index += 2
        elif pattern[index] == "*":
            regex += "[^/]*"
            index += 1
        else:
            regex += re.escape(pattern[index])
            index += 1
    return re.fullmatch(regex, path) is not None


def _parts(command):
    """A compound command is checked part by part."""
    return [part.strip() for part in re.split(r"&&|\|\||;|\|", command) if part.strip()]


def _matches(rule, tool, value):
    name, _, pattern = rule.partition("(")
    pattern = pattern[:-1]
    if name != tool:
        return False
    if tool == "Bash":
        return _bash_rule(pattern, value)
    return _path_rule(pattern, value)


def decide(permissions, tool, value):
    """deny, ask, allow or default (the agent's own mode decides), with
    deny before ask before allow."""
    parts = _parts(value) if tool == "Bash" else [value]
    for kind in ("deny", "ask"):
        if any(_matches(rule, tool, part) for part in parts for rule in permissions[kind]):
            return kind
    if all(any(_matches(rule, tool, part) for rule in permissions["allow"]) for part in parts):
        return "allow"
    return "default"


class ManualListsTest(unittest.TestCase):
    def setUp(self):
        self.permissions = dict(agents.MANUAL_PERMISSIONS)

    def check(self, expected, tool, value):
        self.assertEqual(decide(self.permissions, tool, value), expected, "%s %s" % (tool, value))

    def test_denies_secrets_the_environment_and_skipping_hooks(self):
        for path in (".env", "repos/app/.env", "repos/app/.env.production", "repos/app/certs/server.key",
                     "repos/app/tls.pem", HOME + "/.ssh/id_ed25519", HOME + "/.git-credentials",
                     HOME + "/.config/itm/itm/github-pat.cred"):
            self.check("deny", "Read", path)
        for command in ("printenv", "printenv GITHUB_TOKEN", "env", "env | grep TOKEN",
                        "git commit --no-verify -m x", "git -C repos/app commit -n -m x", "git commit -n",
                        "git commit -m x -n", "git remote show origin", "git config --get remote.origin.url",
                        "git -c core.hooksPath=/dev/null commit -m x", "git config core.hooksPath x",
                        "ls && git push --no-verify", "git remote -v", "git -C repos/app remote get-url origin",
                        "gh auth token", "security find-generic-password -s itm:github-pat -w"):
            self.check("deny", "Bash", command)

    def test_denies_raw_terraform_state_credential_helpers_and_secret_files(self):
        for path in ("repos/app/deploy/db.secret", "repos/app/secret-data/key.txt", "secret-data/a/b.json"):
            self.check("deny", "Read", path)
        for command in ("terraform state show aws_db_instance.main", "terraform -chdir=infra state show x",
                        "terraform state pull", "terraform -chdir=infra state pull > state.json",
                        "terraform show", "terraform show -json plan.out", "terraform -chdir=infra show",
                        "terraform output", "terraform output -json", "terraform -chdir=infra output db_password",
                        "cd infra && terraform output -raw token", "AWS_PROFILE=x terraform state pull",
                        "git config credential.helper", "git config --global credential.helper",
                        "git config --get-regexp credential", "git -C repos/app config --get credential.helper",
                        "gh auth login", "gh auth login --with-token"):
            self.check("deny", "Bash", command)
        for command in ("itm terraform-state infra", "itm terraform-state infra --outputs",
                        "terraform plan", "git config user.email"):
            self.assertNotEqual(decide(self.permissions, "Bash", command), "deny", command)

    def test_asks_before_reaching_github_or_the_network(self):
        for command in ("curl https://example.com", "curl", "wget https://example.com", "gh pr list", "gh",
                        "cd repos/app && curl -s https://example.com", "git push origin feature/x", "git push",
                        "git -C repos/app push origin feature/x", "itm api repos/o/r/issues -X POST -f title=t",
                        "itm api repos/o/r/labels --method POST", "itm api repos/o/r/labels -XPOST",
                        "itm api repos/o/r/labels --meth POST", "itm comment app 12 --body-file x.md",
                        "itm review app 12 --event approve", "itm clone app", "itm clone owner/app",
                        "issue-to-merge comment app 12 --body-file x.md", "issue-to-merge review app 12",
                        "issue-to-merge clone app"):
            self.check("ask", "Bash", command)
        self.check("ask", "Edit", ".claude/settings.json")
        self.check("ask", "Edit", ".itm/config.env")

    def test_review_comment_and_clone_ask_even_with_a_broader_allow_rule(self):
        permissions = dict(self.permissions)
        permissions["allow"] = permissions["allow"] + ("Bash(itm *)", "Bash(issue-to-merge *)")
        for command in ("itm review app 12", "itm comment app 12 --body-file x.md", "itm clone app",
                        "issue-to-merge review app 12", "issue-to-merge comment app 1", "issue-to-merge clone app"):
            self.assertEqual(decide(permissions, "Bash", command), "ask", command)

    def test_allows_what_the_go_ahead_covers(self):
        for command in ("itm branch app --branch feature/x --task t", "itm commit app -m x", "itm push app --pr",
                        "itm merge app 12", "itm ci app 12 --wait", "itm journal commit journal/requests/x.md -m x",
                        "itm doctor", "itm doctor --summary", "issue-to-merge sync-main app",
                        "itm api repos/o/r/pulls"):
            self.check("allow", "Bash", command)

    def test_leaves_the_rest_to_the_person(self):
        for command in ("git commit -m x", "itm credentials set github-pat", "itm push app && rm -rf x",
                        "itm test app -- curl https://example.com", "itm test app -- git push origin x",
                        "itm mutate app spec.json", "itm verify app /", "itm seed app seed.sql"):
            self.check("default", "Bash", command)
        for path in ("repos/app/README.md", "repos/app/.envrc", "AGENTS.md"):
            self.check("default", "Read", path)
        self.check("default", "Edit", "repos/app/.env.example")

    def test_lists_do_not_overlap(self):
        deny, ask, allow = (set(self.permissions[kind]) for kind in ("deny", "ask", "allow"))
        self.assertFalse(deny & ask)
        self.assertFalse(deny & allow)
        self.assertFalse(ask & allow)


class InitSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "work")
        self.settings = os.path.join(self.folder, ".claude", "settings.json")

    def read(self):
        with open(self.settings, encoding="utf-8") as handle:
            return json.load(handle)

    def test_creates_the_settings(self):
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("created  .claude/settings.json (claude)", out)
        permissions = self.read()["permissions"]
        for kind, rules in agents.MANUAL_PERMISSIONS:
            self.assertEqual(permissions[kind], list(rules), kind)

    def test_a_second_run_keeps_the_persons_entries_and_adds_the_missing(self):
        run_itm("init", self.folder)
        settings = self.read()
        settings["model"] = "opus"
        settings["permissions"]["allow"].insert(0, "Bash(make test)")
        settings["permissions"]["deny"].remove("Bash(printenv)")
        settings["permissions"]["deny"].append("Read(./private/**)")
        write(self.settings, json.dumps(settings))
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("updated  .claude/settings.json (claude, 1 entries added)", out)
        again = self.read()
        self.assertEqual(again["model"], "opus")
        self.assertEqual(again["permissions"]["allow"][0], "Bash(make test)")
        self.assertIn("Read(./private/**)", again["permissions"]["deny"])
        self.assertIn("Bash(printenv)", again["permissions"]["deny"])
        for kind, rule in (("deny", "Bash(*terraform output*)"), ("deny", "Bash(git config *credential*)"),
                           ("deny", "Read(**/*.secret)"), ("ask", "Bash(itm clone *)")):
            self.assertIn(rule, again["permissions"][kind])
        code, out, _ = run_itm("init", self.folder)
        self.assertIn("kept     .claude/settings.json (claude)", out)

    def test_existing_settings_without_permissions_get_them(self):
        write(self.settings, '{"model": "sonnet"}\n')
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("updated  .claude/settings.json", out)
        self.assertEqual(self.read()["model"], "sonnet")
        self.assertEqual(self.read()["permissions"]["deny"], list(agents.MANUAL_DENY))

    def test_settings_with_a_bom_are_read(self):
        os.makedirs(os.path.dirname(self.settings))
        with open(self.settings, "w", encoding="utf-8-sig") as handle:
            handle.write('{"model": "sonnet"}')
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read()["model"], "sonnet")

    def test_settings_that_cannot_be_read_stop_before_writing(self):
        for content in ("{not json", '["a list"]', '{"permissions": {"deny": "Bash(env)"}}'):
            write(self.settings, content)
            code, _, err = run_itm("init", self.folder)
            self.assertEqual(code, 1, content)
            self.assertIn("nothing was written", err)
            self.assertIn("fix it by hand", err)
            self.assertFalse(os.path.exists(os.path.join(self.folder, init.MARKER)))
            with open(self.settings, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), content)

    def test_an_agent_without_settings_is_reported_unprotected(self):
        class Bare(agents.Adapter):
            name = "bare"

        write(os.path.join(self.folder, init.MARKER), "ITM_AGENT=bare\n")
        out = io.StringIO()
        with mock.patch.dict(agents.ADAPTERS, {"bare": Bare}), redirect_stdout(out):
            init.execute(mock.Mock(folder=self.folder))
        self.assertIn("the agent bare (ITM_AGENT) has no permission settings: its manual sessions are unprotected",
                      out.getvalue())
        self.assertFalse(os.path.exists(self.settings))

    def test_no_agent_is_reported_unprotected(self):
        write(os.path.join(self.folder, init.MARKER), "ITM_AGENT=none\n")
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("the agent none (ITM_AGENT) has no permission settings", out)
        self.assertFalse(os.path.exists(self.settings))


class DoctorSettingsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.settings = self.root / ".claude" / "settings.json"
        self.cfg = None

    def check(self):
        report = doctor.Report(False)
        out = io.StringIO()
        with redirect_stdout(out):
            doctor.check_agent_settings(report, self.root, self.cfg)
        return report.attention, out.getvalue()

    def edit(self, change):
        settings = json.loads(self.settings.read_text(encoding="utf-8"))
        change(settings["permissions"])
        write(self.settings, json.dumps(settings))

    def test_in_order_after_init(self):
        agents.ClaudeCode().write_manual_settings(self.root)
        attention, out = self.check()
        self.assertEqual(attention, 0, out)
        self.assertIn("[OK]  claude: .claude/settings.json", out)

    def test_missing_settings_are_flagged(self):
        attention, out = self.check()
        self.assertEqual(attention, 1)
        self.assertIn("settings.json is missing", out)

    def test_a_missing_deny_entry_is_flagged(self):
        agents.ClaudeCode().write_manual_settings(self.root)
        self.edit(lambda permissions: permissions["deny"].remove("Bash(*--no-verify*)"))
        attention, out = self.check()
        self.assertEqual(attention, 1)
        self.assertIn("1 deny entry is missing (Bash(*--no-verify*))", out)
        self.assertIn("itm init adds what is missing", out)

    def test_each_entry_of_issue_89_is_flagged_when_missing(self):
        entries = (("deny", "Bash(*terraform state show*)"), ("deny", "Bash(*terraform -chdir=* state pull*)"),
                   ("deny", "Bash(*terraform show*)"), ("deny", "Bash(*terraform output*)"),
                   ("deny", "Bash(git config *credential*)"), ("deny", "Bash(git -C * config *credential*)"),
                   ("deny", "Bash(gh auth login*)"), ("deny", "Read(**/*.secret)"),
                   ("deny", "Read(**/secret-data/**)"), ("ask", "Bash(itm review *)"),
                   ("ask", "Bash(itm comment *)"), ("ask", "Bash(itm clone *)"),
                   ("ask", "Bash(issue-to-merge clone)"))
        for kind, entry in entries:
            if self.settings.exists():
                self.settings.unlink()
            agents.ClaudeCode().write_manual_settings(self.root)
            self.edit(lambda permissions: permissions[kind].remove(entry))
            attention, out = self.check()
            self.assertEqual(attention, 1, entry)
            self.assertIn("1 %s entry is missing (%s)" % (kind, entry), out)

    def test_a_missing_ask_entry_and_an_allowed_denial_are_flagged(self):
        agents.ClaudeCode().write_manual_settings(self.root)

        def change(permissions):
            permissions["ask"].remove("Bash(gh *)")
            permissions["allow"].append("Bash(printenv)")
        self.edit(change)
        attention, out = self.check()
        self.assertEqual(attention, 1)
        self.assertIn("1 ask entry is missing (Bash(gh *))", out)
        self.assertIn("allowed and denied at once: Bash(printenv)", out)

    def test_unreadable_settings_are_flagged(self):
        write(self.settings, "{not json")
        attention, out = self.check()
        self.assertEqual(attention, 1)
        self.assertIn("cannot be read as JSON", out)

    def test_an_agent_without_settings_is_noted_unprotected(self):
        class Bare(agents.Adapter):
            name = "bare"

        self.cfg = {"ITM_AGENT": "bare"}
        with mock.patch.dict(agents.ADAPTERS, {"bare": Bare}):
            attention, out = self.check()
        self.assertEqual(attention, 0)
        self.assertIn("bare: the agent has no permission settings; its manual sessions are unprotected", out)


if __name__ == "__main__":
    unittest.main()
