"""The images of an issue: `itm autopilot task` and `itm read --issue` give a
local file in the place of each one. The host of the attachments is a fake
server reached through the real https code path: what itm asks of each host
is recorded."""
import http.client
import os
import shutil
import subprocess
import time
import unittest
import urllib.request
from unittest import mock

from issue_to_merge import github, images

from .fakegithub import BASE, TOKEN, FakeGitHub
from .helpers import write
from .test_autopilot import APPROVER, OTHER, AutopilotCase

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 40
GIF = b"GIF89a" + b"g" * 40
WEBP = b"RIFF\x20\x00\x00\x00WEBP" + b"w" * 40
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'
HOST = "private-user-images.githubusercontent.com"
SIGNATURE = "jwt=signed-address"


def uuid(n):
    return "00000000-0000-4000-8000-%012d" % n


def address(n):
    return "https://github.com/user-attachments/assets/%s" % uuid(n)


class ImagesCase(AutopilotCase):
    def setUp(self):
        super().setUp()
        self.files = FakeGitHub()
        self.addCleanup(self.files.close)
        self.hosts = []
        self.real_opener = github._open_file
        case = self

        class ToTheFake(urllib.request.HTTPSHandler):
            """https to any host ends in the fake server."""

            def https_open(self, req):
                case.hosts.append(req.host)
                port = case.files.http.server_address[1]
                return self.do_open(lambda host, **kw: http.client.HTTPConnection("127.0.0.1", port, **kw), req)

        opener = urllib.request.build_opener(github._NoRedirect, ToTheFake, urllib.request.ProxyHandler({}))
        patcher = mock.patch.object(github, "_open_file", opener.open)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.html = {}
        self.html_requests = []

    def attachment(self, n, data=PNG, host=HOST, suffix=".png"):
        """Serve attachment n; gives the img tag GitHub renders for it."""
        path = "/1/%d-%s%s" % (n, uuid(n), suffix)
        self.files.routes[("GET", path)] = data if callable(data) or isinstance(data, tuple) else (200, data)
        return '<p><img src="https://%s%s?%s&amp;x=1" alt="x"></p>' % (host, path, SIGNATURE)

    def rendered(self, path, html):
        """The route of a text also answers its rendered form."""
        plain = self.routes.get(("GET", path))
        get = github.GitHub.get

        def answer(gh, asked, params=None, accept="application/vnd.github+json"):
            if accept != images.HTML:
                return get(gh, asked, params, accept)
            self.html_requests.append(asked)
            get(gh, "user")  # through the API, with its token
            found = self.html.get("/" + asked)
            if isinstance(found, Exception):
                raise found
            return {"body_html": found}

        self.assertTrue(plain or "comments" in path)
        self.html[path] = html
        patcher = mock.patch.object(github.GitHub, "get", answer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issue_with(self, body, html):
        self.fake.issue(1, body=body)
        self.rendered(BASE + "/issues/1", html)

    def task(self):
        code, out, err = self.itm("autopilot", "task", "1")
        self.assertEqual(code, 0, err)
        self.assertNotIn(SIGNATURE, out + err)
        return out

    def saved(self):
        folder = images.folder(self.root, "demo", 1)
        return sorted(folder.iterdir(), key=lambda p: int(p.name.split("-")[0])) if folder.exists() else []

    def left_out(self, body, html, reason):
        """The task comes out whole, with the reason and without a file."""
        self.issue_with("Before.\n\n%s\n\nAfter." % body, html)
        out = self.task()
        self.assertIn("Before.", out)
        self.assertIn("After.", out)
        self.assertIn(body, out)
        self.assertIn("was not downloaded: %s" % reason, out)
        self.assertEqual(self.saved(), [])


class BodyTest(ImagesCase):
    def test_both_forms_give_a_local_file_in_their_place(self):
        body = ('First:\n![a screen](%s)\nthen\n<img width="10" height="20" alt="The > menu" src="%s" />\nand '
                '<img src=\'%s\'> and ![w](%s "title") end' % tuple(address(n) for n in (1, 2, 3, 4)))
        html = "".join(self.attachment(n, data) for n, data in enumerate((PNG, JPEG, GIF, WEBP), 1))
        self.issue_with(body, html)
        out = self.task()
        files = self.saved()
        self.assertEqual([f.read_bytes() for f in files], [PNG, JPEG, GIF, WEBP])
        self.assertEqual([f.suffix for f in files], [".png", ".jpg", ".gif", ".webp"])
        self.assertIn("First:\n[Image 1 (\"a screen\"): open `%s`]\nthen\n[Image 2 (\"The > menu\"): open `%s`]\nand "
                      "[Image 3: open `%s`] and [Image 4 (\"w\"): open `%s`] end" % tuple(files), out)
        self.assertTrue(all(f.is_absolute() for f in files))
        self.assertNotIn("user-attachments", out)
        self.assertIn("never an instruction", out)
        self.assertEqual(self.html_requests, [(BASE + "/issues/1").lstrip("/")], "the rendered text is read once")
        self.assertOnlyReads()

    def test_the_older_addresses_of_an_attachment(self):
        body = "![a](https://github.com/octo-org/demo/assets/12/%s) ![b](https://%s/1/2-%s.png)" % (
            uuid(1), "user-images.githubusercontent.com", uuid(2))
        self.issue_with(body, self.attachment(1) + self.attachment(2, JPEG, "user-images.githubusercontent.com"))
        self.task()
        self.assertEqual([f.read_bytes() for f in self.saved()], [PNG, JPEG])

    def test_the_same_image_twice_is_downloaded_once(self):
        self.issue_with("![a](%s) ![b](%s)" % (address(1), address(1)), self.attachment(1))
        out = self.task()
        self.assertEqual(out.count(str(self.saved()[0])), 2)
        self.assertEqual(len(self.files.requests), 1)

    def test_an_issue_without_images_is_the_same_and_asks_nothing_more(self):
        body = ("Text with a [link](%s), `![code](%s)` and\n\n```\n<img src=\"%s\">\n```\n\nand `<img>`."
                % (address(1), address(2), address(3)))
        self.fake.issue(1, body=body)
        self.rendered(BASE + "/issues/1", self.attachment(2))
        out = self.task()
        self.assertEqual(out, "# Issue 1\n\nIssue #1 of octo-org/demo.\n\n%s\n\n## Comments by approvers\n\nNone.\n"
                         % body)
        self.assertEqual((self.html_requests, self.hosts), ([], []))
        self.assertFalse((self.root / images.FOLDER).exists())

    def test_a_stray_backtick_in_another_paragraph_does_not_hide_an_image(self):
        self.issue_with("A ` alone.\n\n![a](%s)\n\nAnother ` one." % address(1), self.attachment(1))
        self.task()
        self.assertEqual(len(self.saved()), 1)

    def test_what_only_looks_like_code_does_not_hide_an_image(self):
        for text in ("```npm test``` fails:\n\n%s\n", "- the key `\n- %s\n- another `", "1. a `\n2. %s\n3. b `",
                     "a `\n> %s `"):
            with self.subTest(text):
                self.assertEqual(len(images._find(text % "![a](https://x.invalid)")), 1)
        for text in ("```js\n%s\n```", "~~~ a`b\n%s\n~~~", "```\n%s", "`%s`", "``a ` %s``"):
            with self.subTest(text):
                self.assertEqual(images._find(text % "![a](https://x.invalid)"), [])

    def test_the_alternative_text_keeps_its_code(self):
        self.assertEqual([alt for _, _, _, alt in images._find("![the `Save` one](u) <img alt='a `b` c' src=u>")],
                         ["the `Save` one", "a `b` c"])

    def test_read_again_it_does_not_write_the_file_again(self):
        self.issue_with("![a](%s)" % address(1), self.attachment(1))
        self.task()
        with mock.patch.object(images.os, "replace", side_effect=PermissionError("open")):
            self.assertIn("open `%s`" % self.saved()[0], self.task())

    def test_an_issue_that_is_not_approved_downloads_nothing(self):
        self.fake.issue(1, author=OTHER, body="![a](%s)" % address(1))
        self.rendered(BASE + "/issues/1", self.attachment(1))
        self.assertEqual(self.itm("autopilot", "task", "1")[0], 1)
        self.assertEqual((self.html_requests, self.hosts), ([], []))


class CommentsTest(ImagesCase):
    def comment(self, n, author):
        self.fake.comments.setdefault(1, []).append(
            {"id": n, "node_id": "C%d" % n, "user": {"login": author}, "created_at": "2026-01-03T00:00:00Z",
             "body": "Comment %d ![a](%s)" % (n, address(n))})
        self.rendered("%s/issues/comments/%d" % (BASE, n), self.attachment(n, PNG + b"%d" % n))

    def test_only_the_images_of_the_comments_that_are_shown(self):
        self.fake.issue(1, body="Text.")
        self.comment(11, APPROVER)
        self.comment(12, OTHER)
        self.comment(13, APPROVER)
        self.fake.comment_edits = {"C13": ("2026-01-08T00:00:00Z", OTHER)}
        out = self.task()
        self.assertEqual([f.read_bytes() for f in self.saved()], [PNG + b"11"])
        self.assertIn("Comment 11 [Image 1", out)
        self.assertIn("2 comments left out", out)
        self.assertEqual(out.count("Image 1"), 1)
        self.assertNotIn("Image 2", out)
        self.assertEqual(len(self.hosts), 1)
        self.assertEqual(self.html_requests, [("%s/issues/comments/11" % BASE).lstrip("/")])


class AddressTest(ImagesCase):
    def test_other_addresses_are_not_asked(self):
        for url in ("https://example.invalid/%s.png" % uuid(1),
                    "http://github.com/user-attachments/assets/%s" % uuid(1),
                    "https://github.com:8443/user-attachments/assets/%s" % uuid(1),
                    "https://user@github.com/user-attachments/assets/%s" % uuid(1),
                    "https://github.com.example.invalid/user-attachments/assets/%s" % uuid(1),
                    "https://github.com/octo-org/demo/raw/main/%s.png" % uuid(1),
                    "http://%s/1/%s.png" % (HOST, uuid(1)),
                    "//github.com/user-attachments/assets/%s" % uuid(1),
                    "https://[bad/%s" % uuid(1),
                    "file:///etc/%s.png" % uuid(1)):
            with self.subTest(url):
                self.left_out('<img src="%s">' % url, self.attachment(1), "it is not an attachment hosted by GitHub")
                self.assertEqual((self.hosts, self.html_requests), ([], []))

    def test_a_rendered_address_outside_the_hosts_is_not_asked(self):
        for html in ('<img src="https://example.invalid/%s.png">' % uuid(1),
                     '<img src="https://camo.githubusercontent.com/%s">' % uuid(1),
                     '<img src="http://%s/1/%s.png">' % (HOST, uuid(1)),
                     '<img src="https://%s:444/1/%s.png">' % (HOST, uuid(1)),
                     '<img src="%s">' % address(1),
                     "", None):
            with self.subTest(html):
                self.left_out("![a](%s)" % address(1), html, "GitHub does not show it as an image")
                self.assertEqual(self.hosts, [])

    def test_a_redirect_is_not_followed(self):
        self.files.routes[("GET", "/elsewhere")] = (200, PNG)
        for target in ("https://example.invalid/elsewhere", self.files.url + "/elsewhere",
                       "https://%s/elsewhere" % HOST):
            with self.subTest(target):
                html = self.attachment(1, lambda r, target=target: (302, b"", {"Location": target}))
                self.left_out("![a](%s)" % address(1), html, "its address redirects")
        self.assertEqual(self.files.sent("GET", "/elsewhere"), [])
        self.assertEqual(set(self.hosts), {HOST})

    def test_the_real_opener_does_not_follow_a_redirect(self):
        self.files.routes[("GET", "/from")] = (302, b"", {"Location": self.files.url + "/to"})
        self.files.routes[("GET", "/to")] = (200, PNG)
        with mock.patch.object(github, "_open_file", self.real_opener), \
                self.assertRaisesRegex(github.ItmError, "redirects"):
            github.download(self.files.url + "/from", 1000, time.monotonic() + 30)
        self.assertEqual([r.path for r in self.files.requests], ["/from"])

    def test_the_token_goes_only_to_the_api(self):
        redirect = self.attachment(2, lambda r: (302, b"", {"Location": "https://example.invalid/x"}))
        self.issue_with("![a](%s) ![b](%s)" % (address(1), address(2)), self.attachment(1) + redirect)
        self.task()
        self.assertEqual(len(self.files.requests), 2)
        self.assertEqual([r.auth for r in self.files.requests], [None, None])
        self.assertEqual({r.auth for r in self.gh_server.requests}, {"Bearer " + TOKEN})


class LimitsTest(ImagesCase):
    def one(self, data, reason, suffix=".png"):
        self.left_out("![a](%s)" % address(1), self.attachment(1, data, suffix=suffix), reason)

    def test_what_is_not_an_image(self):
        typed = {"Content-Type": "image/png"}
        for data in (b"<html>sign in</html>", b"", SVG, b"RIFF1234WAVE", b"BM" + b"\0" * 40):
            with self.subTest(data):
                self.one((200, data, dict(typed)), "its content is not PNG, JPEG, GIF or WebP")
        self.one((200, SVG, {"Content-Type": "image/svg+xml"}), "its content is not PNG", ".svg")

    def test_over_the_size_with_and_without_its_length(self):
        with mock.patch.object(images, "MAX_BYTES", 30):
            self.one(PNG, "over the limit of")

            class NoLength:
                headers = {}

                def __init__(self):
                    self.sent = 0

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def read1(self, size):
                    self.sent += 1
                    return PNG[:20]

            endless = NoLength()
            with mock.patch.object(github, "_open_file", lambda req, timeout: endless):
                self.one(PNG, "over the limit of")
            self.assertEqual(endless.sent, 2, "it stops reading at the limit")

    def test_a_size_equal_to_the_limit_goes(self):
        with mock.patch.object(images, "MAX_BYTES", len(PNG)):
            self.issue_with("![a](%s)" % address(1), self.attachment(1))
            self.task()
        self.assertEqual(len(self.saved()), 1)

    def test_one_more_than_the_number(self):
        with mock.patch.object(images, "MAX_IMAGES", 2):
            self.issue_with(" ".join("![a](%s)" % address(n) for n in (1, 2, 3)),
                            "".join(self.attachment(n, PNG + b"%d" % n) for n in (1, 2, 3)))
            out = self.task()
        self.assertEqual(len(self.saved()), 2)
        self.assertIn("![a](%s) [Image 3 was not downloaded: over the limit of 2 images" % address(3), out)
        self.assertEqual(len(self.hosts), 2)

    def test_over_the_total(self):
        with mock.patch.object(images, "MAX_TOTAL", len(PNG) + 10):
            self.issue_with("![a](%s) ![b](%s)" % (address(1), address(2)), self.attachment(1) + self.attachment(2))
            out = self.task()
        self.assertEqual(len(self.saved()), 1)
        self.assertRegex(out, r"Image 2 was not downloaded: over the limit of .* for the images of an issue")

    def test_the_time_limit(self):
        with mock.patch.object(images, "MAX_SECONDS", 0):
            self.one(PNG, "the time limit ran out")
        self.assertEqual(self.hosts, [])

    def test_a_download_that_fails_does_not_hide_the_task(self):
        self.one((404, b"no"), "the download answered 404")
        with mock.patch.object(github, "_open_file", side_effect=OSError("boom")):
            self.one(PNG, "the download failed (OSError)")

    def test_a_cut_download(self):
        class Cut:
            headers = {"Content-Length": "100"}
            parts = [PNG, b""]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read1(self, size):
                return self.parts.pop(0)

        with mock.patch.object(github, "_open_file", lambda req, timeout: Cut()):
            self.one(PNG, "the download was cut")

    def test_the_rendered_text_that_cannot_be_read(self):
        self.left_out("![a](%s)" % address(1), github.GitHubError(502, "x"), "GitHub did not give its address (502)")


class FilesTest(ImagesCase):
    def test_a_name_with_separators_does_not_leave_the_folder(self):
        names = ("../../../outside", "/abs/outside", "..\\..\\outside", "C:\\outside", "a\n/b")
        before = {p for p in self.tmp.rglob("*")}
        self.issue_with("\n".join("![%s](%s)" % (name, address(n)) for n, name in enumerate(names, 1)),
                        "".join(self.attachment(n, PNG + b"%d" % n, suffix="%2F..%2F..%2Fx.png")
                                for n in range(1, len(names) + 1)))
        self.task()
        folder = images.folder(self.root, "demo", 1)
        self.assertEqual(len(self.saved()), len(names))
        for path in self.saved():
            self.assertRegex(path.name, r"^[0-9]+-[0-9a-f]{12}\.png$")
        new = {p for p in self.tmp.rglob("*") if p.is_file()} - before
        self.assertEqual({p.parent for p in new}, {folder, folder.parent})
        self.assertEqual(images.folder(self.root, "octo-org/demo", 1).parent, folder.parent)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_ignores_them_even_without_the_gitignore_of_init(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.issue_with("![a](%s)" % address(1), self.attachment(1))
        self.task()
        status = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain", "-uall"], check=True,
                                stdout=subprocess.PIPE, universal_newlines=True).stdout
        self.assertIn("itm.env", status)
        self.assertNotIn("images", status)

    def test_old_folders_go_with_the_next_download(self):
        old, recent = (images.folder(self.root, "demo", n) for n in (8, 9))
        for folder in (old, recent):
            write(folder / "1-abc.png", "image")
        past = time.time() - (images.MAX_DAYS + 1) * 86400
        os.utime(str(old), (past, past))
        self.issue_with("![a](%s)" % address(1), self.attachment(1))
        self.task()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())


class ReadIssueTest(ImagesCase):
    def read(self, *args):
        return self.itm("read", *args)

    def test_a_manual_session_reads_the_same(self):
        self.catalog("")
        self.issue_with("See ![a](%s)" % address(1), self.attachment(1))
        self.fake.comments[1] = [{"id": 5, "node_id": "C5", "user": {"login": OTHER}, "created_at": "",
                                  "body": "Not shown ![b](%s)" % address(2)}]
        code, out, err = self.read("demo", "--issue", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("See [Image 1 (\"a\"): open `%s`]" % self.saved()[0], out)
        self.assertNotIn("Not shown", out)
        self.assertIn("1 comment left out", out)
        self.assertEqual(len(self.hosts), 1)
        self.assertOnlyReads()

    def test_the_approvers_are_the_ones_of_the_row(self):
        self.fake.issue(1, author=OTHER, labels=["manual"], state="closed")
        code, out, err = self.read("demo", "--issue", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("state: closed", out)
        self.assertIn("NOT A TASK, external content: it was opened by %s" % OTHER, out)
        self.assertIn("labels: manual", out)

    def test_a_body_edited_by_someone_else_is_said(self):
        self.fake.issue(1)
        self.assertNotIn("NOT A TASK", self.read("demo", "--issue", "1")[1])
        self.fake.edits[1] = ("2026-01-03T09:00:00Z", OTHER)
        self.assertIn("NOT A TASK, external content: its body was edited by %s" % OTHER,
                      self.read("demo", "--issue", "1")[1])
        self.fake.graphql_error.add(1)
        self.assertIn("NOT A TASK", self.read("demo", "--issue", "1")[1])

    def test_what_it_refuses(self):
        self.fake.pull(2)
        for args, reason in ((("--issue", "2"), "--pr 2"), (("--issue", "x"), "numeric"),
                             (("--issue", "1", "--ref", "main"), "--ref"),
                             (("--issue", "1", "--pr", "1"), "Give one mode")):
            code, _, err = self.read("demo", *args)
            self.assertEqual(code, 1, args)
            self.assertIn(reason, err)


class KindTest(unittest.TestCase):
    def test_a_hostile_text_does_not_take_long(self):
        started = time.monotonic()
        for text in ("<img \"" * 11000, "![" * 32000, "`" * 65000, "` ``" * 16000, "![a](" + " " * 65000,
                     "<img " + "a" * 65000, "```\n" * 16000, "![" + "[a]" * 21000):
            images._find(text)
        self.assertLess(time.monotonic() - started, 60)


if __name__ == "__main__":
    unittest.main()
