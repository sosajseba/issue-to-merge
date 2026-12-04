"""Terraform state and outputs with the allow-list mask, like itm
show-config: the state carries in clear what the provider does not mark as
sensitive (the custom_header of a CloudFront origin, for example), and
terraform output -json also shows the sensitive outputs.

  itm terraform-state <folder>                       the addresses of the state (state list)
  itm terraform-state <folder> <resource> [...]      each resource (state show), masked
  itm terraform-state <folder> --outputs             the outputs (output -json), masked
  itm terraform-state <folder> --output <name> --file <path>
                                                     the PEM of an output that is a public key, to a file

  itm terraform-state infra/envs/dev aws_cloudfront_distribution.site

<folder> is the one of the root module, already initialized (terraform
init). Terraform runs inside this process, with the environment of the
session (the cloud profile comes from the backend or the environment), and
its raw output is not written anywhere. It does not take the state lock: it
only reads.

Shown: the address, the blocks, the keys, booleans, numbers (ports,
timeouts), hosts and the options of a closed list (*_protocol_policy,
*_class, *_type...). The rest appears as <hidden: N characters, shape>.
Errors of terraform are shown with their words; a long token with letters
and digits, with its shape.

In --outputs, a value that is a public key is shown whole: a single PEM
PUBLIC KEY block whose DER is a well-formed SubjectPublicKeyInfo of RSA, EC
(P-256, P-384, P-521, secp256k1) or Edwards (Ed25519, Ed448, X25519, X448).
A private key, a certificate, a PEM with something else attached or one
that does not parse stay hidden. --output <name> --file <path> writes that
PEM to a new file without showing it (for openssl or a test); if the output
is not a public key, or the file already exists, nothing is written.

Raw terraform state show, state pull, show and output are the ones to deny
in the permissions of an agent: the state is read with this command.
"""
import os
import subprocess

from .. import mask
from ..base import ItmError

# The executable, in a list: the tests replace it with a fake one.
TERRAFORM = ["terraform"]


def configure(parser):
    parser.add_argument("folder", help="folder of the Terraform root module, already initialized")
    parser.add_argument("resources", nargs="*", metavar="resource",
                        help="address of a resource of the state (aws_x.name, module.m.aws_x.name[\"k\"])")
    parser.add_argument("--outputs", action="store_true", help="the outputs of the root module (terraform output -json)")
    parser.add_argument("--output", metavar="name", help="an output that is a public key, with --file")
    parser.add_argument("--file", metavar="path", help="new file where the PEM of --output is written")


def _terraform(folder, arguments):
    command = TERRAFORM + ["-chdir=" + folder] + arguments
    env = dict(os.environ, TF_IN_AUTOMATION="1", TF_INPUT="0")
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env=env)
    except OSError as error:
        raise ItmError("terraform could not run: %s. It has to be on the PATH." % (error.strerror or error))
    return (result.returncode, result.stdout.decode("utf-8", errors="replace"),
            result.stderr.decode("utf-8", errors="replace"))


def _error(code, text, what):
    print("# terraform %s exited with %d:" % (what, code))
    for line in text.splitlines():
        print(mask.mask_prose(line))


def execute(args):
    folder = os.path.abspath(args.folder)
    if not os.path.isdir(folder):
        raise ItmError("The folder %s does not exist." % args.folder)
    if not any(name.endswith(".tf") for name in os.listdir(folder)):
        raise ItmError("%s has no .tf files: give the folder of the root module." % args.folder)
    if args.outputs and args.resources:
        raise ItmError("--outputs goes alone, without resources.")
    if bool(args.output) != bool(args.file):
        raise ItmError("--output and --file go together.")
    if args.output and (args.outputs or args.resources):
        raise ItmError("--output goes alone, without --outputs or resources.")

    if args.output:
        target = os.path.abspath(args.file)
        if os.path.exists(target):
            raise ItmError("%s already exists: it is not overwritten." % args.file)
        code, out, err = _terraform(folder, ["output", "-json", "-no-color"])
        if code:
            _error(code, err, "output")
            return 1
        pem = mask.public_key_from_outputs(out, args.output)
        with open(target, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(pem)
        print("Public key of the output %s written to %s." % (args.output, args.file))
        return 0

    if not args.resources and not args.outputs:
        # Addresses are names of the code, not values: they are shown whole.
        code, out, err = _terraform(folder, ["state", "list"])
        if code:
            _error(code, err, "state list")
            return 1
        for line in out.splitlines():
            print(line if mask.TF_ADDRESS.match("# " + line + ":") else mask.shape(line))
        return 0

    print(mask.HEADER)
    if args.outputs:
        code, out, err = _terraform(folder, ["output", "-json", "-no-color"])
        if code:
            _error(code, err, "output")
            return 1
        print("# --- outputs of %s" % args.folder)
        for line in mask.mask_outputs(out):
            print(line)
        return 0

    failed = 0
    for resource in args.resources:
        code, out, err = _terraform(folder, ["state", "show", "-no-color", resource])
        if code:
            _error(code, err, "state show %s" % resource)
            failed += 1
            continue
        for line in mask.mask_terraform(out):
            print(line)
    return 1 if failed else 0
