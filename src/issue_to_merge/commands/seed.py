"""Apply a file (a SQL script, fixtures) to the instance of the local
environment of a copy of a repo, through the repo's own --seed verb.

  itm seed <repo>[@<n>] <file> [--instance N]

The repo must be declared in catalog/instances.tsv and its script must have
the optional verb --seed (docs/instances.md): itm runs
`<script> --instance N --seed` in the copy with the file on its standard
input, and the script applies it to that instance. How (psql in a container,
sqlite3, an HTTP call) is the repo's business, but the row of the repo says
what its seed input is, in the fourth column:

  psql    the script hands the file to psql. Before running it, itm reads the
          file as psql does and refuses it whole, naming the line, if it
          carries anything with which psql runs a system command: \!, an
          output to a pipe, backticks, \copy ... program, the editor, \i
          or an unquoted variable (:name; quote it, :'name' or :"name").
          \set, \gset, \echo and \if keep working.
  other   the script reads it some other way, and checking it is its own
          business.

Without the fourth column, itm seed refuses: it cannot know whether the file
reaches a shell.

The instance is the copy's own prepared one, or the one asked for with
--instance N (which must be the copy's own); in the clone, the default
environment (0). A worktree without its instance is refused: it never falls
back to the default environment. Before seeding, --env is read to know the
instance's values: they are hidden in what is shown, and so is every line
that looks like a credential. Exits with the code of the script.
"""
from pathlib import Path

from .. import config, instances, psqlcheck
from ..base import ItmError, info
from ..repos import WORKTREE_NAME_RE, resolve_repo


def configure(parser):
    parser.add_argument("repo", help="a repo of repos/, or <repo>@<n> for a worktree per issue")
    parser.add_argument("file", help="the file to apply")
    parser.add_argument("--instance", type=instances.number,
                        help="the instance (1 to 9; without it, the copy's own, or the default one)")


def execute(args):
    root = config.require_root()
    copy = resolve_repo(root, args.repo)
    m = WORKTREE_NAME_RE.match(args.repo)
    repo = m.group("repo") if m else args.repo
    declaration = instances.declared(root, repo)
    try:
        content = Path(args.file).read_bytes()
    except OSError as error:
        raise ItmError("%s could not be read: %s." % (args.file, error.strerror or error))
    if not content.strip():
        raise ItmError("%s is empty: there is nothing to seed." % args.file)
    if declaration.seed_input is None:
        raise ItmError("%s does not say what its --seed does with the file: add a fourth column to its row of %s, "
                       "psql (itm checks the file first) or other (the script checks it itself). "
                       "docs/instances.md says how." % (repo, instances.DECLARATIONS))
    if declaration.seed_input == instances.SEED_PSQL:
        psqlcheck.check_bytes(content)
    n = instances.choose(root, args.repo, args.instance)
    values = list(instances.env(copy, args.repo, declaration, n).values())
    where = "instance %d" % n if n else "the default environment"
    info("seeding %s into %s of %s" % (Path(args.file).name, where, args.repo))
    proc = instances.run(copy, declaration, n, "--seed", stdin=content)
    output = (proc.stdout or b"").decode("utf-8", "replace") + (proc.stderr or b"").decode("utf-8", "replace")
    for line in instances.redact(output, values).splitlines():
        info("  " + line)
    if proc.returncode != 0:
        info("Not seeded (exit %d): %s --seed failed." % (proc.returncode, declaration.script))
    else:
        info("Seeded: %s into %s." % (Path(args.file).name, where))
    return proc.returncode
