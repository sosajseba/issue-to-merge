"""The catalog rows a repo carries for itself (.itm/catalog/ of the repo):
read in any work folder, the work folder's rows only make it stricter, a
change to them is the person's to merge, and itm init and itm update say
which work folder rows repeat them."""
import shutil
import tempfile
import unittest
from pathlib import Path

from issue_to_merge import instances, repocatalog, testenv
from issue_to_merge.base import ItmError
from issue_to_merge.commands.merge import load_mutations, load_reserved, reserved_paths

from .fakegithub import BASE, HEAD, REPO
from .helpers import run_itm, write
from .test_merge import MergeCase

OWN = BASE + "/contents/.itm/catalog/"


class Folder(unittest.TestCase):
    """A work folder with a clone of demo in repos/."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="itm-repocatalog-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)
        write(self.root / "itm.env", "# shared defaults\n")
        (self.root / "repos" / "demo" / ".git").mkdir(parents=True)

    def own(self, name, text):
        write(self.root / "repos" / "demo" / ".itm" / "catalog" / name, text)

    def work(self, name, text):
        write(self.root / "catalog" / name, text)


class ReadTest(Folder):
    def test_rows_of_a_repo_get_the_repo_in_front_and_keep_their_line(self):
        text = "# folder\treason\n\nserver\troles\n"
        self.assertEqual(list(repocatalog.rows(text, repo="demo")), [(3, ["demo", "server", "roles"])])
        self.assertEqual(list(repocatalog.rows("demo\tserver\troles\r\n")), [(1, ["demo", "server", "roles"])])

    def test_a_file_that_is_not_there_is_none_and_one_that_cannot_be_read_fails(self):
        self.assertIsNone(repocatalog.read(self.root / "repos" / "demo" / ".itm" / "catalog" / "x.tsv", "x"))
        write(self.root / "repos" / "demo" / ".itm", "a file where a folder goes")
        with self.assertRaisesRegex(ItmError, "cannot be read"):
            repocatalog.read(self.root / "repos" / "demo" / ".itm" / "catalog" / "x.tsv", "x")
        (self.root / "repos" / "demo" / ".itm").unlink()
        (self.root / "repos" / "other" / ".git").mkdir(parents=True)
        (self.root / "repos" / "other" / ".itm" / "catalog" / "reserved.tsv").mkdir(parents=True)
        with self.assertRaisesRegex(ItmError, "reserved.tsv of other cannot be read"):
            repocatalog.of_clones(self.root, "reserved.tsv")


class InstancesTest(Folder):
    def test_the_repo_declares_its_own_instances(self):
        self.own("instances.tsv", "# script\turl\tseed\nscripts/dev.sh\tAPP_URL,CONSOLE_URL\tpsql\n")
        found = instances.load(self.root)["demo"]
        self.assertEqual((found.script, found.url_variables, found.seed_input),
                         ("scripts/dev.sh", ("APP_URL", "CONSOLE_URL"), "psql"))
        self.assertEqual(instances.declared(self.root, "demo").script, "scripts/dev.sh")

    def test_a_work_folder_row_that_says_the_same_is_fine(self):
        self.own("instances.tsv", "dev.sh\tAPP_URL\tpsql\n")
        self.work("instances.tsv", "Demo\tdev.sh\tAPP_URL\tpsql\nother\tdev.py\t-\n")
        self.assertEqual(sorted(instances.load(self.root)), ["demo", "other"])

    def test_a_work_folder_row_cannot_change_the_repos_declaration(self):
        self.own("instances.tsv", "dev.sh\tAPP_URL\tpsql\n")
        for row in ("demo\tdev.sh\tAPP_URL\tother\n", "demo\tdev.sh\tAPP_URL\n", "demo\tother.sh\tAPP_URL\tpsql\n"):
            self.work("instances.tsv", row)
            with self.assertRaisesRegex(ItmError, r"\.itm/catalog/instances\.tsv of demo:1 declares demo, and "
                                                  r"catalog/instances\.tsv says something else", msg=row):
                instances.load(self.root)

    def test_a_malformed_own_row_names_the_repos_file(self):
        for row, fragment in [("dev.sh\n", "two columns"), ("demo\tdev.sh\t-\n", "not a variable name"),
                              ("dev.sh\t-\n" * 2, "already declared"), ("dev.sh\t-\tsqlite\n", "psql or other")]:
            self.own("instances.tsv", row)
            with self.assertRaises(ItmError, msg=row) as caught:
                instances.load(self.root)
            self.assertIn(".itm/catalog/instances.tsv of demo:", str(caught.exception))
            self.assertIn(fragment, str(caught.exception), row)


class SerialTest(Folder):
    def test_the_repos_and_the_work_folders_add_up(self):
        self.own("serial-suites.tsv", "server\troles are shared\n")
        self.assertEqual(testenv.serial_reason(self.root, "demo", "server", "go test ./..."), "roles are shared")
        self.work("serial-suites.tsv", "demo\tweb\ta global queue\n")
        self.assertEqual(testenv.serial_reason(self.root, "demo", "server", "go test ./..."), "roles are shared")
        self.assertEqual(testenv.serial_reason(self.root, "demo", "web", "npm test"), "a global queue")
        self.assertIsNone(testenv.serial_reason(self.root, "demo", "docs", "npm test"))

    def test_a_malformed_own_row_fails(self):
        for row in ("server\n", "demo\tserver\twhy\n", "../x\twhy\n"):
            self.own("serial-suites.tsv", row)
            with self.assertRaisesRegex(ItmError, r"serial-suites\.tsv of demo:1", msg=row):
                testenv.load_serial(self.root)


class LoadersOfMergeTest(Folder):
    def test_the_repos_reserved_paths_and_the_work_folders_add_up(self):
        own = "# pattern\treason\tmode\nsrc/gate/**\tthe gate\nsrc/rules.py\tthe rules\tkind\n"
        found = load_reserved(self.root, ["demo"], with_mode=True, own=own)
        self.assertEqual([(reason, mode) for _, reason, mode in found],
                         [("a path reserved in .itm/catalog/reserved.tsv (the gate)", "person")] * 2
                         + [("a path reserved in .itm/catalog/reserved.tsv (the rules)", "kind")])
        self.work("reserved.tsv", "demo\tsrc/app.py\tthe app\n")
        extra = load_reserved(self.root, ["demo"], own=own)
        files = [{"filename": p} for p in ("src/app.py", "src/gate/check.py", "src/other.py")]
        self.assertEqual([path for path, _ in reserved_paths(files, extra)], ["src/app.py", "src/gate/check.py"])

    def test_a_work_folder_row_cannot_take_a_reserved_path_away(self):
        # Whatever the work folder says of the path, the repo's row still
        # reserves it.
        self.work("reserved.tsv", "demo\tsrc/gate/**\tthe gate\tkind\n")
        extra = load_reserved(self.root, ["demo"], with_mode=True, own="src/gate/**\tthe gate\n")
        self.assertIn("person", [mode for _, _, mode in extra])

    def test_a_malformed_own_reserved_row(self):
        for row in ("src/app.py\n", "demo\tsrc/app.py\tthe app\tperson\textra\n", "src/app.py\twhy\tsomeone\n",
                    "/src\twhy\n"):
            with self.assertRaisesRegex(ItmError, r"^\.itm/catalog/reserved\.tsv:1", msg=row):
                load_reserved(self.root, ["demo"], own=row)

    def test_the_repo_requires_mutations_with_or_without_the_work_folder(self):
        self.assertEqual(load_mutations(self.root, ["demo"], own="the tests must bite\n"),
                         "the tests must bite, in .itm/catalog/mutations.tsv:1")
        self.work("mutations.tsv", "demo\tthe controls\n")
        self.assertEqual(load_mutations(self.root, ["demo"], own="# why\nthe tests must bite\n"),
                         "the controls, in catalog/mutations.tsv:1; the tests must bite, in "
                         ".itm/catalog/mutations.tsv:2")
        with self.assertRaisesRegex(ItmError, r"\.itm/catalog/mutations\.tsv:1: one column"):
            load_mutations(self.root, ["demo"], own="demo\tthe tests must bite\n")


class RepeatedTest(Folder):
    def test_the_rows_that_the_repo_now_carries(self):
        self.own("reserved.tsv", "src/gate/**\tthe gate\n")
        self.own("mutations.tsv", "the tests must bite\n")
        self.own("serial-suites.tsv", "server\troles\n")
        self.own("instances.tsv", "dev.sh\tAPP_URL\n")
        self.work("reserved.tsv", "demo\tsrc/gate/**\tanother reason\ndemo\tsrc/app.py\tthe app\n"
                                  "demo\tsrc/gate/**\tthe gate\tkind\nother\tsrc/gate/**\tthe gate\n")
        self.work("mutations.tsv", "# repo\treason\nDemo\tthe controls\n")
        self.work("serial-suites.tsv", "demo\t./server\troles\ndemo\tweb\tqueue\n")
        self.work("instances.tsv", "demo\tdev.sh\tAPP_URL\n")
        self.assertEqual(repocatalog.repeated(self.root), [
            "catalog/instances.tsv:1 repeats a row that demo carries (.itm/catalog/instances.tsv of demo): it can "
            "be removed",
            "catalog/mutations.tsv:2 repeats a row that demo carries (.itm/catalog/mutations.tsv of demo): it can "
            "be removed",
            "catalog/serial-suites.tsv:1 repeats a row that demo carries (.itm/catalog/serial-suites.tsv of demo): "
            "it can be removed",
            "catalog/reserved.tsv:1 repeats a row that demo carries (.itm/catalog/reserved.tsv of demo): it can be "
            "removed",
        ])

    def test_nothing_to_say_without_own_rows(self):
        self.work("reserved.tsv", "demo\tsrc/app.py\tthe app\n")
        self.assertEqual(repocatalog.repeated(self.root), [])

    def test_itm_init_says_it(self):
        self.own("mutations.tsv", "the tests must bite\n")
        self.work("mutations.tsv", "demo\tthe tests must bite\n")
        code, out, err = run_itm("init", str(self.root), cwd=str(self.root))
        self.assertEqual(code, 0, out + err)
        self.assertIn("  catalog  catalog/mutations.tsv:1 repeats a row that demo carries", out)


class MergeWithTheReposCatalogTest(MergeCase):
    def own(self, name, text, status=200):
        self.routes[("GET", OWN + name)] = lambda q: (status, text.encode("utf-8")) if status == 200 else \
            (status, {"message": text})

    def test_a_path_the_repo_reserves_read_on_the_head(self):
        self.own("reserved.tsv", "src/app.py\tthe code of the controls\n")
        self.refused("it touches a path reserved in .itm/catalog/reserved.tsv (the code of the controls): "
                     "src/app.py. The person merges")
        asked = self.gh_server.sent("GET", OWN + "reserved.tsv")
        self.assertEqual([r.query.get("ref") for r in asked], [[HEAD]])

    def test_without_its_own_rows_it_merges(self):
        self.own("reserved.tsv", "# nothing reserved\n")
        self.assertTrue(self.merge()["merged"])

    def test_a_change_to_the_repos_own_catalog_is_the_persons(self):
        self.files = [{"filename": ".itm/catalog/reserved.tsv", "status": "modified"}]
        self.refused("it touches the repo's own catalog (.itm/catalog/): .itm/catalog/reserved.tsv")
        self.files = [{"filename": ".ITM/Catalog/mutations.tsv", "status": "removed"}]
        self.refused("the repo's own catalog")

    def test_its_catalog_that_cannot_be_read_stops_the_merge(self):
        self.own("mutations.tsv", "unavailable", status=500)
        self.refused(".itm/catalog/mutations.tsv of the repo could not be read on %s" % HEAD[:12])

    def test_a_malformed_own_row_stops_the_merge(self):
        self.own("reserved.tsv", "src/app.py\n")
        self.refused(".itm/catalog/reserved.tsv:1: two columns")

    def test_the_repo_requires_mutations(self):
        self.own("mutations.tsv", "the tests must bite\n")
        self.merge_options = {"mutated": None, "copy": "repos/.wt/demo-5"}
        self.refused("requires mutations (the tests must bite, in .itm/catalog/mutations.tsv:1) and no run")
        self.lines.clear()
        self.merge_options = {"mutated": HEAD}
        self.assertTrue(self.merge()["merged"])

    def test_the_work_folders_own_repo_does_not_read_it(self):
        self.own("reserved.tsv", "src/app.py\tthe app\n")
        self.merge_options["clone"] = "work-folder"
        self.merge()
        self.assertEqual(self.gh_server.sent("GET", OWN + "reserved.tsv"), [])
        self.assertEqual(REPO, "demo")


if __name__ == "__main__":
    unittest.main()
