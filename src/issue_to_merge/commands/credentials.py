"""The credentials of the work folder, encrypted by the operating system.

  itm credentials check          which credentials are loaded (never their value)
  itm credentials set <name>     store one. Needs your own terminal, not an agent's
  itm credentials rm <name>      remove it from the store. Also from your own terminal
  itm credentials verify         check that each one authenticates (only HTTP codes)
                                 and, with git over SSH, which account GitHub
                                 recognizes the key of the SSH agent as

Only this account on this machine can get them back, under the prefix in
ITM_CREDSTORE_PREFIX:
- on Windows, encrypted with your user's DPAPI key in the Credential Manager
  (Control Panel > Windows Credentials), where they can also be seen and
  removed;
- on macOS, in your login Keychain, as the password of the service
  "<prefix>:<name>", where Keychain Access shows it and can remove it;
- on Linux, encrypted with systemd-creds --user (systemd 256+) in
  ~/.config/itm/<prefix>/<name>.cred.

There is no "get": the commands that use a credential read it inside their own
process.
"""
import getpass
import sys

from .. import config, credstore, ssh
from ..base import ItmError, is_terminal
from ..github import TOKEN_NAME, GitHubError, client

# The scopes of a classic token that issue-to-merge uses. Any other one is
# reported.
EXPECTED_SCOPES = {"repo", "public_repo", "read:org"}


def configure(parser):
    parser.add_argument("action", choices=["check", "set", "rm", "verify", "get"])
    parser.add_argument("name", nargs="?", help="name of the credential (set, rm)")


def check(cfg):
    if not credstore.available():
        print("There is no credential store: %s." % credstore.unavailable_reason())
        return 1
    print("Credentials of the work folder (prefix %s):\n" % cfg.credstore_prefix)
    missing = 0
    for name in credstore.KNOWN_SECRETS:
        if credstore.secret_exists(name, cfg):
            print("  [OK]      %s" % name)
        else:
            print("  [MISSING] %s\n            %s" % (name, credstore.description(name, cfg)))
            missing += 1
    print()
    if missing:
        print("%d missing. Load them in your own terminal with: itm credentials set <name>" % missing)
        return 1
    print("Every credential is loaded.")
    return 0


def set_secret(cfg, name, stdin=None, prompt=getpass.getpass):
    credstore.require_known(name)
    # The value is read without echo from the terminal: it never goes as an
    # argument, so it does not stay in the command line, in the shell history
    # or in the transcript of an automated session.
    stdin = stdin if stdin is not None else sys.stdin
    if not is_terminal(stdin):
        raise ItmError("set needs an interactive terminal. Run it yourself in your console, not from an agent.")
    print(credstore.description(name, cfg), file=sys.stderr)
    value = prompt('Paste the value of "%s" (it is not shown) and press Enter: ' % name).strip()
    if not value:
        raise ItmError("No value was entered.")
    credstore.write_secret(name, value, cfg)
    print("Secret %s stored." % name, file=sys.stderr)
    return 0


def remove(cfg, name, stdin=None):
    # Removing is the person's too: an agent could leave the work folder
    # without its token.
    credstore.require_known(name)
    stdin = stdin if stdin is not None else sys.stdin
    if not is_terminal(stdin):
        raise ItmError("rm needs an interactive terminal. Run it yourself in your console, not from an agent.")
    if credstore.remove_secret(name, cfg):
        print("Secret %s removed." % name, file=sys.stderr)
        return 0
    print("The secret %s did not exist." % name, file=sys.stderr)
    return 1


def _report(service, status, detail=""):
    if status == 200:
        print("  [OK]     %-20s HTTP %s %s" % (service, status, detail))
        return True
    print("  [FAILED] %-20s HTTP %s %s" % (service, status or "no answer", detail))
    return False


def verify(cfg, make_client=client, github_auth=ssh.github_auth):
    """Exit code 0 if every credential authenticates. `make_client` and
    `github_auth` are for the tests (a fake server, a fake ssh)."""
    print("Verifying the credentials:\n")
    fails = 0
    token_user = None
    if credstore.secret_exists(TOKEN_NAME, cfg):
        scopes = None
        try:
            gh = make_client(cfg)
        except ItmError as error:
            print("  [FAILED] %-20s %s" % ("GitHub", error))
            gh, fails = None, fails + 1
        for service, path, detail in (("GitHub", "user", ""),
                                      ("GitHub repos", "user/repos?per_page=1", "(the token's access to repos)")):
            if gh is None:
                break
            try:
                status, headers, data = gh.request("GET", path)
                scopes = headers.get("X-OAuth-Scopes", scopes)
                if path == "user" and isinstance(data, dict) and isinstance(data.get("login"), str):
                    token_user = data["login"]
            except GitHubError as error:
                status = error.status
            except ItmError:
                status = None
            if not _report(service, status, detail):
                fails += 1
        # A classic token declares its scopes; a fine-grained one does not.
        if scopes is not None:
            declared = sorted(s.strip() for s in scopes.split(",") if s.strip())
            print("  scopes of the classic token: %s" % (", ".join(declared) or "(none)"))
            extra = [s for s in declared if s not in EXPECTED_SCOPES]
            if extra:
                print("  [!!]     scopes issue-to-merge does not use: %s (check whether you need them)"
                      % ", ".join(extra))
    else:
        print("  [MISSING] %s" % TOKEN_NAME)
        fails += 1
    token_fails = fails

    # git over SSH: the credential is the key the agent holds. GitHub answers
    # with the user of the key, never with an organization: it has to be the
    # owner of the repos or the user of the token.
    if cfg.git_protocol == "ssh":
        user, problem = github_auth()
        expected = [n.lower() for n in (cfg.github_owner, token_user) if n]
        if user and expected and user.lower() not in expected:
            print("  [FAILED] %-20s the key authenticates as %s, not as %s" % (
                "GitHub SSH", user, " nor ".join(n for n in (cfg.github_owner, token_user) if n)))
            fails += 1
        elif user:
            print("  [OK]     %-20s the agent's key authenticates as %s" % ("GitHub SSH", user))
        else:
            print("  [FAILED] %-20s %s" % ("GitHub SSH", problem))
            fails += 1

    print()
    if fails:
        hint = " HTTP 401/403 = the token is invalid, expired or lacks permissions." if token_fails else ""
        print("%d check(s) failed.%s" % (fails, hint))
        return 1
    print("Every credential authenticates.")
    return 0


def execute(args):
    root = config.require_root()
    cfg = config.load(root)
    if args.action == "get":
        raise ItmError("There is no reading from the command line: the commands that use a credential read it "
                       "inside their own process.")
    if args.action in ("set", "rm") and not args.name:
        raise ItmError("The name is missing. See --help.")
    if args.action in ("check", "verify") and args.name:
        raise ItmError("%s takes no name. See --help." % args.action)
    if args.action == "check":
        return check(cfg)
    if args.action == "set":
        return set_secret(cfg, args.name)
    if args.action == "rm":
        return remove(cfg, args.name)
    return verify(cfg)
