"""itm terraform-state with a fake terraform: the state of an origin with a
secret custom_header, its outputs, the public keys that are written to a file
and the refusals, and an error of terraform."""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

from issue_to_merge import mask
from issue_to_merge.base import ItmError
from issue_to_merge.commands import terraform_state

from . import keys
from .helpers import write
from .test_mask import ORIGIN_SECRET, OUTPUTS, STATE

FAKE_TERRAFORM = """import sys
arguments = sys.argv[1:]
assert arguments[0].startswith("-chdir=")
asked = arguments[1:]
if asked[:2] == ["state", "list"]:
    print("aws_cloudfront_distribution.site")
    print('module.dns.aws_route53_record.alias["app"]')
elif asked[:2] == ["state", "show"] and asked[-1] == "aws_cloudfront_distribution.site":
    sys.stdout.write(open(sys.argv[0] + ".state", encoding="utf-8").read())
elif asked[:2] == ["state", "show"]:
    sys.stderr.write("Error: No instance found for the given address %s\\n" % "{}")
    sys.exit(1)
elif asked[:2] == ["output", "-json"]:
    sys.stdout.write(open(sys.argv[0] + ".outputs", encoding="utf-8").read())
else:
    sys.exit(2)
""".replace("{}", ORIGIN_SECRET)


def run_command(arguments):
    parser = argparse.ArgumentParser()
    terraform_state.configure(parser)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = terraform_state.execute(parser.parse_args(arguments))
    return code, out.getvalue()


class TerraformStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fake = os.path.join(self.tmp.name, "terraform.py")
        write(fake, FAKE_TERRAFORM)
        write(fake + ".state", STATE)
        write(fake + ".outputs", OUTPUTS)
        self.module = os.path.join(self.tmp.name, "dev")
        write(os.path.join(self.module, "main.tf"), "terraform {}\n")
        saved = list(terraform_state.TERRAFORM)
        terraform_state.TERRAFORM[:] = [sys.executable, fake]
        self.addCleanup(terraform_state.TERRAFORM.__setitem__, slice(None), saved)

    def test_a_resource_masked(self):
        code, out = run_command([self.module, "aws_cloudfront_distribution.site"])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(mask.HEADER))
        self.assertNotIn(ORIGIN_SECRET, out)
        self.assertIn("http_port", out)

    def test_outputs_masked_but_public_keys(self):
        code, out = run_command([self.module, "--outputs"])
        self.assertEqual(code, 0)
        self.assertNotIn(ORIGIN_SECRET, out)
        self.assertIn('"value": 8788', out)
        self.assertIn('"sensitive": false', out)
        self.assertIn(json.dumps(keys.PEM_RSA), out)
        self.assertIn(json.dumps(keys.PEM_EC), out)
        self.assertNotIn(keys.PRIVATE_BODY, out)
        self.assertNotIn("attached ", out)
        self.assertIn('"value": "<hidden:', out)

    def test_a_public_key_to_a_file(self):
        target = os.path.join(self.tmp.name, "signing.pem")
        code, out = run_command([self.module, "--output", "signing_public", "--file", target])
        self.assertEqual(code, 0)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), keys.PEM_RSA)
        self.assertNotIn(keys.PEM_RSA.splitlines()[1], out)

    def test_refusals_of_output_to_a_file(self):
        existing = os.path.join(self.tmp.name, "existing.pem")
        write(existing, "kept\n")
        for name, reason in (("private", "not a public key"), ("mixed", "not a public key"),
                             ("signing_public", "already exists"), ("missing", "no output")):
            target = existing if reason == "already exists" else os.path.join(self.tmp.name, name + ".pem")
            with self.assertRaisesRegex(ItmError, reason, msg=name) as caught:
                run_command([self.module, "--output", name, "--file", target])
            self.assertNotIn(keys.PRIVATE_BODY, str(caught.exception))
            self.assertNotIn(ORIGIN_SECRET, str(caught.exception))
            if target != existing:
                self.assertFalse(os.path.exists(target), name)
        with open(existing, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "kept\n")

    def test_the_addresses_of_the_state(self):
        code, out = run_command([self.module])
        self.assertEqual(code, 0)
        self.assertIn('module.dns.aws_route53_record.alias["app"]', out)

    def test_an_error_keeps_its_words_without_a_long_token(self):
        code, out = run_command([self.module, "aws_s3_bucket.other"])
        self.assertEqual(code, 1)
        self.assertIn("No instance found", out)
        self.assertNotIn(ORIGIN_SECRET, out)

    def test_wrong_arguments_are_refused(self):
        for arguments, reason in (([self.tmp.name], ".tf files"),
                                  ([os.path.join(self.tmp.name, "nope")], "does not exist"),
                                  ([self.module, "aws_x.y", "--outputs"], "--outputs goes alone"),
                                  ([self.module, "--output", "x"], "go together"),
                                  ([self.module, "--outputs", "--output", "x", "--file", "y"], "goes alone")):
            with self.assertRaisesRegex(ItmError, reason, msg=str(arguments)):
                run_command(arguments)

    def test_without_terraform(self):
        terraform_state.TERRAFORM[:] = [os.path.join(self.tmp.name, "no-such-terraform")]
        with self.assertRaisesRegex(ItmError, "terraform could not run"):
            run_command([self.module])


if __name__ == "__main__":
    unittest.main()
