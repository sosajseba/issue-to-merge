"""Show configuration files (.env, appsettings, Helm values, Kubernetes
manifests) masked by an allow-list. It is the way to read them from the first
command: they carry secrets in clear, some without a name that gives them
away.

  itm show-config <file> [<file> ...]
  git show origin/main:values.yaml | itm show-config -

Keys and structure are shown; of the values, only booleans, numbers, hosts,
URLs without credentials and plain words. Everything else appears as
<hidden: N characters, shape>. Of a connection string, the server and the
database.

Of a versioned template (.env.example, *.sample, *.template) the comments
are shown too, because they are documentation of the repo; the value of a
commented-out variable (# KEY=value) stays masked.

A file that cannot be read stops the command: nothing after it is shown.
"""
import sys

from .. import mask
from ..base import ItmError


def configure(parser):
    parser.add_argument("files", nargs="+", metavar="file", help="file to show, or - to read the standard input")


def _read(path):
    if path == "-":
        return sys.stdin.buffer.read(), "stdin"
    try:
        with open(path, "rb") as handle:
            return handle.read(), path
    except OSError as error:
        raise ItmError("%s could not be read: %s." % (path, error.strerror or error))


def execute(args):
    print(mask.HEADER)
    for path in args.files:
        data, label = _read(path)
        template = mask.is_template(label)
        print("# --- %s%s" % (label, " (template: comments in clear)" if template else ""))
        for line in mask.mask_bytes(data, template):
            print(line)
    return 0
