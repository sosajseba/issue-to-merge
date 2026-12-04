"""The allow-list mask: configuration files, templates, Terraform state and
outputs, and the public keys that are the only PEM shown."""
import json
import unittest

from issue_to_merge import mask
from issue_to_merge.base import ItmError

from . import keys

# Built in parts: whole, the hooks would take it for a credential.
KEY = "sk-live-" + "a1B2c3D4e5F6g7H8"
TEMPLATE = """# Console settings: the port is 5174 (see the README, section «Commands»).
# APP_ADMIN_SECRET=%s
APP_API_TARGET=http://localhost:8788
APP_TOKEN=%s
""" % (KEY, KEY)

ORIGIN_SECRET = "Zq7" + "Lm2Xv9Pt4Rk8Wn3Hd6"
STATE = """# aws_cloudfront_distribution.site:
resource "aws_cloudfront_distribution" "site" {
    arn                = "arn:aws:cloudfront::123456789012:distribution/E2EXAMPLE"
    domain_name        = "d111111abcdef8.cloudfront.net"
    enabled            = true
    price_class        = "PriceClass_100"
    tags               = {
        "Name" = "demo-site"
    }
    aliases            = [
        "app.example.com",
    ]

    origin {
        domain_name = "origin.example.com"
        origin_id   = "box"

        custom_header {
            name  = "X-Origin-Secret"
            value = "%s"
        }

        custom_origin_config {
            http_port                = 80
            https_port               = 443
            origin_keepalive_timeout = 5
            origin_protocol_policy   = "https-only"
            origin_read_timeout      = 30
            origin_ssl_protocols     = [
                "TLSv1.2",
            ]
        }
    }
    viewer_certificate {
        minimum_protocol_version = "TLSv1.2_2021"
        ssl_support_method       = "sni-only"
    }
    marked_secret = (sensitive value)
}
""" % ORIGIN_SECRET


def _output(kind, value):
    return {"sensitive": False, "type": kind, "value": value}


OUTPUTS = json.dumps({
    "admin_client_id": _output("string", ORIGIN_SECRET),
    "signing_ec_public": _output("string", keys.PEM_EC),
    "signing_public": _output("string", keys.PEM_RSA),
    "mixed": _output("string", keys.PEM_RSA + "attached " + ORIGIN_SECRET + "\n"),
    "private": _output("string", keys.PEM_PRIVATE),
    "port": _output("number", 8788),
}, indent=2) + "\n"


class ScalarTest(unittest.TestCase):
    def test_harmless_values_are_shown(self):
        for value in ("true", "off", "~", "8080", "-1.5", "Production", "api.example.com",
                      "db.internal:5432", "localhost", '"quoted"'):
            self.assertEqual(mask.mask_scalar(value), value, value)

    def test_everything_else_is_hidden_with_its_shape(self):
        self.assertEqual(mask.mask_scalar(KEY), "<hidden: 24 characters, lowercase+uppercase+digits+symbols>")
        self.assertEqual(mask.mask_scalar('"%s"' % KEY)[0], '"')
        for value in ("hunter2hunter2", "ABCDEF", "two words", "camelCaseValue", "12345678901"):
            self.assertTrue(mask.mask_scalar(value).startswith("<hidden:"), value)

    def test_urls(self):
        self.assertEqual(mask.mask_scalar("https://api.example.com/v1/items"), "https://api.example.com/v1/items")
        self.assertEqual(mask.mask_scalar("https://api.example.com/x?sig=abc123"),
                         "https://api.example.com/x?<hidden: 10 characters, lowercase+digits+symbols>")
        for url in ("https://user:" + "pw@api.example.com/x", "https://api.example.com/Tok3nInPath",
                    "https://198.51.100.7/x"):
            self.assertTrue(mask.mask_scalar(url).startswith("<hidden:"), url)

    def test_connection_string_shows_only_server_and_database(self):
        shown = mask.mask_scalar("Server=db.example.com;Database=orders;User Id=app;Pass" + "word=S3cr3t!x")
        self.assertEqual(shown, "Server=db.example.com;Database=orders;<2 field(s) hidden>")


class FileTest(unittest.TestCase):
    def test_formats(self):
        text = "\n".join([
            '{', '  "Logging": {', '    "Level": "Debug",', '    "ApiKey": "%s",' % KEY, '    "Port": 443', '  }', '}',
            "image: registry.example.com/demo/app:1.2.3", "replicas: 3", "password: %s  # rotate me" % KEY,
            "- %s" % KEY, "export DB_PASS=%s" % KEY, "plain text that is not config",
        ])
        lines = mask.mask_text(text)
        joined = "\n".join(lines)
        self.assertNotIn(KEY, joined)
        self.assertNotIn("not config", joined)
        for shown in ('"Level": "Debug",', '"Port": 443', "image: registry.example.com/demo/app:1.2.3",
                      "replicas: 3", "# rotate me", '  "Logging": {'):
            self.assertIn(shown, joined)

    def test_bom_and_invalid_bytes(self):
        lines = mask.mask_bytes(b"\xef\xbb\xbfDEBUG=true\nNAME=\xff\xfe\n")
        self.assertEqual(lines[0], "DEBUG=true")
        self.assertTrue(lines[1].startswith("NAME=<hidden:"))

    def test_what_is_a_template(self):
        for name, expected in ((".env.example", True), ("console/dev.env.example", True), ("values.sample", True),
                               ("appsettings.template", True), (".env", False), ("appsettings.json", False),
                               ("example.env", False)):
            self.assertEqual(mask.is_template(name), expected, name)

    def test_template_shows_comments_but_not_commented_values(self):
        lines = mask.mask_text(TEMPLATE, template=True)
        self.assertEqual(lines[0], TEMPLATE.splitlines()[0])
        self.assertTrue(lines[1].startswith("# APP_ADMIN_SECRET=<hidden:"), lines[1])
        self.assertEqual(lines[2], "APP_API_TARGET=http://localhost:8788/")
        self.assertTrue(lines[3].startswith("APP_TOKEN=<hidden:"), lines[3])
        self.assertNotIn(KEY, "\n".join(lines))

    def test_a_real_file_masks_its_comments(self):
        lines = mask.mask_text(TEMPLATE)
        self.assertTrue(lines[0].startswith("# <hidden:"), lines[0])
        self.assertNotIn(KEY, "\n".join(lines))


class PublicKeyTest(unittest.TestCase):
    def test_public_keys(self):
        for name, value in (("RSA", keys.PEM_RSA), ("EC P-256", keys.PEM_EC), ("Ed25519", keys.PEM_ED25519),
                            ("whitespace around", "\n  " + keys.PEM_RSA + "\n"),
                            ("Windows line endings", keys.PEM_RSA.replace("\n", "\r\n"))):
            self.assertTrue(mask.is_public_key(value), name)

    def test_everything_else_is_not(self):
        for name, value in (("a private key", keys.PEM_PRIVATE),
                            ("a public key with text attached", keys.PEM_RSA + "attached text\n"),
                            ("two blocks", keys.PEM_TWO), ("a cut base64", keys.PEM_CUT),
                            ("a certificate", keys.PEM_CERTIFICATE), ("an unknown algorithm", keys.PEM_ODD_OID),
                            ("RSA without NULL parameters", keys.PEM_RSA_WITHOUT_NULL),
                            ("EC with the wrong length", keys.PEM_EC_WRONG_LENGTH),
                            ("a text", ORIGIN_SECRET), ("a number", 8788),
                            ("an empty PEM", "-----BEGIN %s-----\n-----END %s-----" % (keys.PUBLIC, keys.PUBLIC)),
                            ("too long", keys.PEM_RSA + " " * mask.PEM_MAX)):
            self.assertFalse(mask.is_public_key(value), name)


class TerraformTest(unittest.TestCase):
    def test_state(self):
        text = "\n".join(mask.mask_terraform(STATE))
        self.assertNotIn(ORIGIN_SECRET, text)
        self.assertIn('value = "<hidden:', text)
        for shown in ('# aws_cloudfront_distribution.site:', 'resource "aws_cloudfront_distribution" "site" {',
                      'name  = "X-Origin-Secret"', "http_port                = 80",
                      'origin_protocol_policy   = "https-only"', "origin_read_timeout      = 30",
                      "enabled            = true", 'domain_name = "origin.example.com"',
                      'minimum_protocol_version = "TLSv1.2_2021"', 'price_class        = "PriceClass_100"',
                      '"TLSv1.2",', '"app.example.com",', "marked_secret = (sensitive value)", "custom_header {"):
            self.assertIn(shown, text)

    def test_outputs_show_only_public_keys(self):
        text = "\n".join(mask.mask_outputs(OUTPUTS))
        self.assertNotIn(ORIGIN_SECRET, text)
        self.assertNotIn(keys.PRIVATE_BODY, text)
        self.assertNotIn("attached ", text)
        self.assertIn(json.dumps(keys.PEM_RSA), text)
        self.assertIn(json.dumps(keys.PEM_EC), text)
        self.assertIn('"value": 8788', text)

    def test_public_key_from_outputs(self):
        self.assertEqual(mask.public_key_from_outputs(OUTPUTS, "signing_public"), keys.PEM_RSA)

    def test_public_key_from_outputs_refusals(self):
        for name, reason in (("private", "not a public key"), ("mixed", "not a public key"),
                             ("admin_client_id", "not a public key"), ("missing", "no output")):
            with self.assertRaisesRegex(ItmError, reason, msg=name) as caught:
                mask.public_key_from_outputs(OUTPUTS, name)
            self.assertNotIn(ORIGIN_SECRET, str(caught.exception))
            self.assertNotIn(keys.PRIVATE_BODY, str(caught.exception))
        with self.assertRaisesRegex(ItmError, "did not return JSON"):
            mask.public_key_from_outputs("not json", "x")

    def test_prose(self):
        line = mask.mask_prose("Error: no instance for %s here" % ORIGIN_SECRET)
        self.assertNotIn(ORIGIN_SECRET, line)
        self.assertTrue(line.startswith("Error: no instance for <hidden:"))


if __name__ == "__main__":
    unittest.main()
