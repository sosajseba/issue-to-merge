"""itm catalog refresh and search: the cache of the account's repos, against a
fake GitHub."""
import json

from issue_to_merge import catalog

from .fakegithub import ME, OWNER, GitHubCase
from .helpers import write

REPOS = [
    {"name": "demo", "description": "The demo\tapp\n", "private": False, "visibility": "public", "archived": False},
    {"name": "old-widget", "description": None, "private": True, "visibility": "private", "archived": True},
    {"name": "widget-kit", "description": "Widgets for demos", "private": False, "archived": False},
]


class CatalogCacheTest(GitHubCase):
    def setUp(self):
        super().setUp()
        write(self.root / "catalog" / "repos.tsv", "# name\tgroup\tdescription\ndemo\tapps\tThe catalog demo\n")
        self.routes[("GET", "/user")] = (200, {"login": OWNER})
        self.routes[("GET", "/user/repos")] = (200, REPOS)

    def cache(self):
        return json.loads((self.root / ".itm" / "repos-cache.json").read_text(encoding="utf-8"))

    def test_refresh_writes_the_cache_and_says_how_many(self):
        code, out, _ = self.itm("catalog", "refresh")
        self.assertEqual(code, 0)
        self.assertIn("3 repos of %s cached" % OWNER, out)
        by_name = {r["name"]: r for r in self.cache()["repos"]}
        self.assertEqual(sorted(by_name), ["demo", "old-widget", "widget-kit"])
        self.assertEqual(by_name["demo"]["description"], "The demo app")
        self.assertEqual(by_name["old-widget"], {"name": "old-widget", "description": "",
                                                  "visibility": "private", "archived": True})
        self.assertEqual(by_name["widget-kit"]["visibility"], "public")
        request = self.gh_server.sent("GET", "/user/repos")[0]
        self.assertEqual(request.query["affiliation"], ["owner"])
        self.assertNoWrites()

    def test_refresh_follows_the_pages(self):
        def first(request):
            if request.query.get("page") == ["2"]:
                return 200, REPOS[2:]
            return 200, REPOS[:2], {"Link": '<%s/user/repos?page=2>; rel="next"' % self.gh_server.url}
        self.routes[("GET", "/user/repos")] = first
        self.assertEqual(self.itm("catalog", "refresh")[0], 0)
        self.assertEqual(len(self.cache()["repos"]), 3)

    def test_another_account_lists_its_public_repos(self):
        self.routes[("GET", "/user")] = (200, {"login": ME})
        self.routes[("GET", "/users/%s/repos" % OWNER)] = (200, REPOS[:1])
        code, out, _ = self.itm("catalog", "refresh")
        self.assertEqual(code, 0)
        self.assertIn("1 repos of", out)
        self.assertEqual(self.gh_server.sent("GET", "/user/repos"), [])

    def test_a_failed_refresh_keeps_the_old_cache(self):
        self.itm("catalog", "refresh")
        self.routes[("GET", "/user/repos")] = (500, {"message": "boom"})
        code, _, err = self.itm("catalog", "refresh")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.cache()["repos"]), 3)

    def test_search_lists_the_catalog_first_then_the_cache_marked(self):
        self.itm("catalog", "refresh")
        code, out, _ = self.itm("catalog", "search", "widget")
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 2, out)
        self.assertIn("old-widget", lines[0])
        self.assertIn("not in catalog", lines[0])
        self.assertIn("(private, archived)", lines[0])
        self.assertIn("widget-kit", lines[1])
        code, out, _ = self.itm("catalog", "search", "demo")
        lines = out.strip().splitlines()
        # demo is in the catalog: listed once, as a catalog row; widget-kit
        # matches by its description, after it.
        self.assertEqual([("not in catalog" in line) for line in lines], [False, True], out)
        self.assertIn("The catalog demo", lines[0])
        self.assertIn("widget-kit", lines[1])

    def test_search_without_a_cache_works_as_before(self):
        code, out, _ = self.itm("catalog", "search", "demo")
        self.assertEqual(code, 0)
        self.assertNotIn("not in catalog", out)
        code, out, _ = self.itm("catalog", "search", "widget")
        self.assertEqual(code, 1)
        self.assertIn("No repo of catalog/repos.tsv matches", out)
        self.assertNotIn("cache", out)

    def test_a_broken_cache_is_an_error_not_an_empty_one(self):
        write(self.root / ".itm" / "repos-cache.json", "{not json")
        code, _, err = self.itm("catalog", "search", "demo")
        self.assertEqual(code, 1)
        self.assertIn("itm catalog refresh", err)

    def test_nothing_matches_in_the_catalog_nor_the_cache(self):
        self.itm("catalog", "refresh")
        code, out, _ = self.itm("catalog", "search", "zzz")
        self.assertEqual(code, 1)
        self.assertIn("or of the cache", out)

    def test_cache_entry_defaults(self):
        self.assertEqual(catalog.cache_entry({"name": "x", "private": True})["visibility"], "private")
