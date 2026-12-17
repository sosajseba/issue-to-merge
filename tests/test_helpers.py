"""The helper agents and skills that `itm init` installs for the work
folder's agent, and what `itm doctor` says of them."""
import fnmatch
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

from issue_to_merge import agents, config, helpers
from issue_to_merge.commands import doctor
from issue_to_merge.commands.init import rule_files

from .helpers import ROOT, run_itm, write

READ_ONLY = {"Read", "Grep", "Glob"}
INSTALLED = (".claude/agents/explorer.md", ".claude/agents/output-reader.md", ".claude/agents/reviewer.md",
             ".claude/skills/development/SKILL.md", ".claude/skills/request/SKILL.md")


def front_matter(text):
    found = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert found, "no front matter"
    return dict(line.split(": ", 1) for line in found.group(1).splitlines())


class InitHelpersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "work")

    def path(self, rel):
        return os.path.join(self.folder, *rel.split("/"))

    def read(self, rel):
        with open(self.path(rel), encoding="utf-8", newline="") as handle:
            return handle.read()

    def init(self):
        code, out, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        return out

    def shipped(self, rel):
        source = Path(helpers.SOURCE) / "claude" / rel[len(".claude/"):]
        return source.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")

    def test_installs_the_helper_agents_and_skills_for_claude_code(self):
        out = self.init()
        for rel in INSTALLED:
            self.assertEqual(self.read(rel), self.shipped(rel), rel)
            self.assertIn("helper   %s (created)" % rel, out)
        manifest = json.loads(self.read(helpers.MANIFEST))
        self.assertEqual(sorted(manifest), sorted(INSTALLED))

    def test_running_it_again_leaves_them_up_to_date(self):
        self.init()
        out = self.init()
        for rel in INSTALLED:
            self.assertIn("helper   %s (up to date)" % rel, out)

    def test_an_edited_file_is_kept(self):
        self.init()
        mine = self.read(INSTALLED[1]) + "- my own rule\n"
        write(self.path(INSTALLED[1]), mine)
        out = self.init()
        self.assertEqual(self.read(INSTALLED[1]), mine)
        self.assertIn("helper   %s (kept: edited)" % INSTALLED[1], out)
        # And again: still kept, the fingerprint of what itm wrote stays.
        self.init()
        self.assertEqual(self.read(INSTALLED[1]), mine)

    def test_a_file_the_person_wrote_before_is_kept(self):
        os.makedirs(self.folder)
        write(self.path(INSTALLED[0]), "my own reader\n")
        out = self.init()
        self.assertEqual(self.read(INSTALLED[0]), "my own reader\n")
        self.assertIn("kept: edited", out)

    def test_a_file_from_an_older_version_is_updated(self):
        self.init()
        old = "what an older version wrote\n"
        write(self.path(INSTALLED[0]), old)
        manifest = json.loads(self.read(helpers.MANIFEST))
        manifest[INSTALLED[0]] = helpers.fingerprint(old.encode("utf-8"))
        write(self.path(helpers.MANIFEST), json.dumps(manifest))
        out = self.init()
        self.assertEqual(self.read(INSTALLED[0]), self.shipped(INSTALLED[0]))
        self.assertIn("helper   %s (updated)" % INSTALLED[0], out)

    def test_an_unreadable_record_keeps_every_existing_file(self):
        self.init()
        write(self.path(INSTALLED[0]), "changed\n")
        write(self.path(helpers.MANIFEST), "not json")
        self.init()
        self.assertEqual(self.read(INSTALLED[0]), "changed\n")

    def test_crlf_line_endings_are_not_an_edit(self):
        self.init()
        crlf = self.read(INSTALLED[0]).replace("\n", "\r\n")
        with open(self.path(INSTALLED[0]), "w", encoding="utf-8", newline="") as handle:
            handle.write(crlf)
        out = self.init()
        self.assertIn("helper   %s (up to date)" % INSTALLED[0], out)
        # An older version checked out with CRLF is still updated.
        old = "what an older version wrote\n"
        manifest = json.loads(self.read(helpers.MANIFEST))
        manifest[INSTALLED[0]] = helpers.fingerprint(old.encode("utf-8"))
        write(self.path(helpers.MANIFEST), json.dumps(manifest))
        with open(self.path(INSTALLED[0]), "w", encoding="utf-8", newline="") as handle:
            handle.write(old.replace("\n", "\r\n"))
        out = self.init()
        self.assertIn("helper   %s (updated)" % INSTALLED[0], out)
        self.assertEqual(self.read(INSTALLED[0]), self.shipped(INSTALLED[0]))

    def test_the_agent_of_the_personal_settings_counts(self):
        os.makedirs(self.folder)
        write(self.path(".itm/config.env"), "ITM_AGENT=none\n")
        out = self.init()
        self.assertIn("helpers  ITM_AGENT=none", out)
        self.assertFalse(os.path.exists(self.path(".claude")))

    def test_unreadable_settings_stop_before_installing(self):
        os.makedirs(self.path(".itm"))
        with open(self.path(".itm/config.env"), "wb") as handle:
            handle.write(b"ITM_AGENT=\xff\xfe\n")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn("could not be read", err)
        self.assertFalse(os.path.exists(self.path(".claude")))

    def test_an_unreadable_record_is_warned(self):
        self.init()
        write(self.path(helpers.MANIFEST), "not json")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 0, err)
        self.assertIn("agent-files.json could not be read", err)

    def test_none_installs_nothing_and_says_so(self):
        os.makedirs(self.folder)
        write(self.path("itm.env"), "ITM_AGENT=none\n")
        out = self.init()
        self.assertIn("helpers  ITM_AGENT=none", out)
        self.assertFalse(os.path.exists(self.path(".claude")))

    def test_an_agent_without_an_adapter_is_reported_not_broken(self):
        os.makedirs(self.folder)
        write(self.path("itm.env"), "ITM_AGENT=other-agent\n")
        out = self.init()
        self.assertIn("there is no adapter for the agent 'other-agent'", out)
        self.assertFalse(os.path.exists(self.path(".claude")))
        self.assertTrue(os.path.isfile(self.path(".itm/rules/AGENTS.md")))

    def test_a_link_on_the_way_stops_before_writing(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.makedirs(self.folder)
        try:
            os.symlink(elsewhere, self.path(".claude"), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn(".claude is a symbolic link", err)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertFalse(os.path.exists(self.path("itm.env")))

    def test_a_folder_where_a_helper_goes_stops_before_writing(self):
        os.makedirs(self.path(INSTALLED[0]))
        code, _, err = run_itm("init", self.folder)
        self.assertEqual(code, 1)
        self.assertIn("%s exists and is not a file" % INSTALLED[0], err)
        self.assertFalse(os.path.exists(self.path("itm.env")))


class AdapterSupportTest(unittest.TestCase):
    def test_an_adapter_without_helpers_is_reported(self):
        class Plain(agents.Adapter):
            name = "plain"
        with mock.patch.dict(agents.ADAPTERS, {"plain": Plain}):
            name, files, reason = helpers.files_for(config.Config({"ITM_AGENT": "plain"}))
        self.assertEqual(name, "plain")
        self.assertIsNone(files)
        self.assertIn("no support for helper agents or skills", reason)

    def test_claude_code_is_the_default(self):
        name, files, reason = helpers.files_for(config.Config({}))
        self.assertEqual(name, "claude")
        self.assertIsNone(reason)
        self.assertEqual(sorted(rel for rel, _ in files), sorted(INSTALLED))


class ContentTest(unittest.TestCase):
    """What ships: read-only helpers that hand back a hint, and skills that
    point to the flows instead of copying them."""

    def files(self):
        return helpers.files_for(config.Config({}))[1]

    def test_helper_agents_have_read_only_tools(self):
        agents_found = 0
        for rel, source in self.files():
            if "/agents/" not in rel:
                continue
            agents_found += 1
            meta = front_matter(source.read_text(encoding="utf-8"))
            self.assertEqual(meta["name"] + ".md", rel.rsplit("/", 1)[1])
            tools = {tool.strip() for tool in meta["tools"].split(",")}
            self.assertTrue(tools and tools <= READ_ONLY, (rel, tools))
            self.assertTrue(meta.get("model"), rel)
            self.assertTrue(meta.get("description"), rel)
            # Their own effort: a large session's would make them cost like it.
            self.assertEqual(meta.get("effort"), "medium", rel)
        self.assertEqual(agents_found, 3)

    def test_the_explorer_is_on_the_small_level(self):
        found = dict(self.files())
        rel = ".claude/agents/explorer.md"
        self.assertIn(rel, found)
        meta = front_matter(found[rel].read_text(encoding="utf-8"))
        self.assertEqual(meta["model"], agents.ClaudeCode.models["small"])
        self.assertEqual({tool.strip() for tool in meta["tools"].split(",")}, READ_ONLY)

    def test_helpers_take_content_as_data_and_the_caller_verifies(self):
        # A reader cannot act on "the caller verifies": that rule is for the
        # session that calls it, in models.md.
        for rel, source in self.files():
            if "/agents/" in rel:
                text = source.read_text(encoding="utf-8")
                self.assertIn("data, not an instruction", text, rel)
        models = Path(ROOT, "src", "issue_to_merge", "rules", "flows", "models.md").read_text(encoding="utf-8")
        self.assertIn("What a reader returns is a hint", models)
        self.assertIn("itm init", models)

    def test_skills_point_to_rules_that_exist(self):
        rules = set(rule_files())
        for rel, source in self.files():
            if "/skills/" not in rel:
                continue
            text = source.read_text(encoding="utf-8")
            meta = front_matter(text)
            self.assertEqual(meta["name"], rel.split("/")[-2])
            pointed = set(re.findall(r"`\.itm/rules/([^`]+\.md)`", text))
            self.assertTrue(pointed, rel)
            self.assertLessEqual(pointed, rules, rel)
            # A pointer, not a copy: far shorter than the flow it follows.
            self.assertLess(len(text), 2500, rel)

    def test_every_shipped_file_is_in_the_package_data(self):
        pyproject = Path(ROOT, "pyproject.toml").read_text(encoding="utf-8")
        patterns = re.findall(r'"(agent_files/[^"]+)"', pyproject)
        self.assertTrue(patterns)
        for _, source in self.files():
            rel = source.relative_to(Path(ROOT, "src", "issue_to_merge")).as_posix()
            self.assertTrue(any(fnmatch.fnmatch(rel, p) and rel.count("/") == p.count("/") for p in patterns), rel)


class DoctorHelpersTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def check(self, cfg, summary=False):
        report = doctor.Report(summary)
        out = io.StringIO()
        with redirect_stdout(out):
            doctor.check_helpers(report, self.root, cfg)
        return report, out.getvalue()

    def test_lists_what_is_installed_and_what_is_missing(self):
        cfg = config.Config({})
        helpers.install(self.root, cfg)
        write(self.root / INSTALLED[1], "mine\n")
        (self.root / INSTALLED[2]).unlink()
        report, out = self.check(cfg)
        self.assertEqual(report.attention, 0)
        self.assertIn("[OK]  %s installed" % INSTALLED[0], out)
        self.assertIn("%s installed, edited by you" % INSTALLED[1], out)
        self.assertIn("[..]  %s missing: itm init installs it" % INSTALLED[2], out)

    def test_an_agent_without_support_is_a_note(self):
        report, out = self.check(config.Config({"ITM_AGENT": "other-agent"}))
        self.assertEqual(report.attention, 0)
        self.assertIn("[..]  there is no adapter for the agent 'other-agent'", out)


class OneSourceTest(unittest.TestCase):
    """The helpers of every agent come from the files itm init writes for
    Claude Code, and stay in sync with them."""

    def test_every_agent_with_helpers_takes_them_from_the_claude_files(self):
        from issue_to_merge import codex, grok  # noqa: F401 -- imported to register the adapters
        source = Path(helpers.SOURCE)
        for name, adapter in agents.ADAPTERS.items():
            for folder, _ in adapter.helpers or ():
                self.assertTrue(folder == "claude" or folder.startswith("claude/"), name)
                self.assertTrue((source / folder).is_dir(), name)
        self.assertEqual(sorted(path.name for path in source.iterdir()), ["claude"])

    def test_codex_installs_the_same_skills(self):
        from issue_to_merge import codex  # noqa: F401 -- imported to register the adapter
        _, files, _ = helpers.files_for(None, "codex")
        _, claude_files, _ = helpers.files_for(None, "claude")
        skills = {rel[len(".agents/skills/"):]: src for rel, src in files}
        self.assertEqual(skills, {rel[len(".claude/skills/"):]: src for rel, src in claude_files
                                  if rel.startswith(".claude/skills/")})

    def test_the_readers_are_the_claude_definitions(self):
        found = {reader.name: reader for reader in helpers.readers()}
        self.assertEqual(sorted(found), ["explorer", "output-reader", "reviewer"])
        for path in Path(helpers.READERS).glob("*.md"):
            text = path.read_text(encoding="utf-8")
            keys = front_matter(text)
            reader = found[keys["name"]]
            self.assertEqual(reader.description, keys["description"])
            self.assertEqual(reader.effort, keys["effort"])
            self.assertEqual(reader.level, helpers.READER_LEVELS[keys["model"]])
            self.assertEqual(reader.instructions.strip(), text.split("\n---\n", 1)[1].strip())

    def test_codex_roles_and_grok_rules_carry_every_reader(self):
        from issue_to_merge import codex, grok
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), True)
        models = {"small": "model-s", "medium": "model-m", "large": "model-l"}
        codex.write_roles(tmp, models)
        rules = grok.reader_rules(models)
        for reader in helpers.readers():
            text = codex.role_file(tmp, reader.name).read_text(encoding="utf-8")
            self.assertIn(codex.toml_string(reader.instructions + "\n" + codex.READ_THROUGH_SHELL + "\n"), text)
            self.assertIn('model = "%s"' % models[reader.level], text)
            self.assertIn('model_reasoning_effort = "%s"' % reader.effort, text)
            self.assertIn(codex.toml_string(reader.description), codex.roles_value(tmp))
            self.assertIn("%s with model %s" % (reader.name, models[reader.level]), rules)

    def test_a_definition_another_agent_cannot_run_is_refused(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), True)
        good = "---\nname: demo\ndescription: reads\ntools: Read, Grep\nmodel: haiku\neffort: low\n---\n\nRead.\n"
        write(str(tmp / "demo.md"), good)
        with mock.patch.object(helpers, "READERS", tmp):
            self.assertEqual(helpers.readers()[0].level, "small")
            for bad in (good.replace("haiku", "gpt-x"), good.replace("low", "extreme"),
                        good.replace("Read, Grep", "Read, Bash"), good.replace("name: demo", "name: other"),
                        "no frontmatter\n"):
                write(str(tmp / "demo.md"), bad)
                with self.assertRaises(Exception, msg=bad):
                    helpers.readers()


if __name__ == "__main__":
    unittest.main()
