"""Set up the work folder for you on this machine: your git identity, the
GitHub account that owns your repos and how git talks to GitHub.

  itm setup                                     asks for what is missing
  itm setup --email <email> --name "<name>" --github <account> [options] [--yes]

Run it at the root of a work folder (itm init creates one), and again to change
something: it always rewrites .itm/config.env, keeping a backup of the
previous one.

What it does: writes .itm/config.env, writes the hooks in .itm/hooks/, applies
identity, hooks and SSH to the work folder (if it is a git repository) and to
the repos already in repos/, and tells you which credentials are missing. It
does not touch the global git configuration and stores no credential: you do
that with "itm credentials set" in your own terminal.
"""
import re
import sys
import time

from .. import config, credstore
from .. import gitutil as git
from ..base import ItmError, info
from ..hooks import write_hooks
from ..repos import apply_identity, apply_ssh, install_hooks, list_repos, system_ssh
from .credentials import check as check_credentials

EMAIL_RE = re.compile(r"^[^\s@\"']+@[^\s@\"']+\.[^\s@\"']+\Z")
PREFIX_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}\Z")
# A value goes into a KEY=value line: no line breaks, and no quote at the ends
# (the reader would take them off).
NAME_RE = re.compile(r"^(?![\"'])[^\r\n]{0,100}(?<![\"'])\Z")


def _one_line(value):
    """True if the value stays one line for the reader of .itm/config.env:
    str.splitlines() also splits on \\x0b, \\x0c, \\x1c-\\x1e, \\x85, U+2028 and
    U+2029, and every control character is refused too."""
    return all(c.isprintable() for c in value) and len(("x" + value + "x").splitlines()) == 1


def configure(parser):
    parser.add_argument("--email", help="git identity (user.email) for the repos")
    parser.add_argument("--name", help="git user.name for the repos")
    parser.add_argument("--github", help="GitHub account or organization that owns your repos")
    parser.add_argument("--protocol", choices=config.PROTOCOLS,
                        help="git with GitHub over ssh (the default, with the SSH agent) or https")
    parser.add_argument("--credstore-prefix", dest="prefix",
                        help="prefix in the credential store (default %s)" % config.DEFAULT_PREFIX)
    parser.add_argument("--no-revoke-check", action="store_true",
                        help="turn off the TLS revocation check in git's network commands (antivirus that "
                             "intercepts TLS)")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")


def _interactive(args, stdin):
    try:
        return stdin.isatty() and not args.yes
    except (AttributeError, ValueError):
        return False


def execute(args, stdin=None, ask_input=input):
    root = config.require_root()
    current = config.load(root)
    interactive = _interactive(args, stdin if stdin is not None else sys.stdin)

    def ask(value, question, default):
        if value:
            return value
        if not interactive:
            return default
        answer = ask_input("%s%s: " % (question, " [%s]" % default if default else "")).strip()
        return answer or default

    info("Setting up the work folder %s\n" % root)
    if not git.out(["--version"]):
        raise ItmError("git was not found.")

    email = ask(args.email, "git e-mail for the repos",
                current.git_email or git.out(["config", "--global", "--get", "user.email"]) or "")
    name = ask(args.name, "git name (user.name)",
               current.git_name or git.out(["config", "--global", "--get", "user.name"]) or "")
    if not EMAIL_RE.match(email or ""):
        raise ItmError("Invalid e-mail: %r. Give it with --email." % email)
    if not NAME_RE.match(name or "") or not _one_line(name or ""):
        raise ItmError("Invalid name: %r. Give it with --name, in one line and without quotes." % name)
    owner = ask(args.github, "GitHub account or organization that owns your repos", current.github_owner)
    if not config.OWNER_RE.match(owner or ""):
        raise ItmError("Invalid GitHub account: %r. Give it with --github." % owner)
    protocol = ask(args.protocol, "git with GitHub over ssh or https", current.git_protocol).lower()
    if protocol not in config.PROTOCOLS:
        raise ItmError("Invalid protocol: %r. Use ssh or https." % protocol)
    prefix = ask(args.prefix, "Prefix in the credential store", current.credstore_prefix)
    if not PREFIX_RE.match(prefix or "") or prefix in (".", ".."):
        raise ItmError("Invalid prefix: %r. Letters, digits, dot, hyphen and underscore, up to 32." % prefix)
    no_revoke = "1" if args.no_revoke_check or current.no_revoke_check else "0"

    info("\n.itm/config.env will be written with:")
    info("  git            %s <%s>" % (name or "(no name)", email))
    info("  github         %s, git over %s" % (owner, protocol.upper()))
    info("  credentials    prefix %s" % prefix)
    if no_revoke == "1":
        info("  git network    without the TLS revocation check")
    if interactive and ask_input("Confirm? [y/N]: ").strip().lower() not in ("y", "yes"):
        raise ItmError("Cancelled; nothing was written.")

    # --- Local configuration ---------------------------------------------------
    config_file = root / config.CONFIG_FILE
    config_file.parent.mkdir(parents=True, exist_ok=True)
    if config_file.is_file():
        backup = config_file.with_name("config.env.bak-" + time.strftime("%Y%m%d%H%M%S"))
        backup.write_bytes(config_file.read_bytes())
    with open(str(config_file), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(
            "# Personal configuration of this work folder. Written by itm setup; never versioned.\n"
            "# It overrides itm.env. Format KEY=value, without expansion.\n"
            "# Generated on %s.\n\n"
            "ITM_GIT_EMAIL=%s\nITM_GIT_NAME=%s\nITM_GITHUB_OWNER=%s\nITM_GIT_PROTOCOL=%s\n"
            "ITM_CREDSTORE_PREFIX=%s\nITM_GIT_NO_REVOKE_CHECK=%s\n"
            % (time.strftime("%Y-%m-%d"), email, name, owner, protocol, prefix, no_revoke))
    cfg = config.load(root)
    # What is applied is what was read back, so it has to be what was checked.
    if (cfg.git_email, cfg.git_name, cfg.github_owner, cfg.git_protocol, cfg.credstore_prefix) != (
            email, name, owner, protocol, prefix):
        raise ItmError("%s does not read back as it was written: check it by hand; nothing was applied."
                       % config_file)
    info("Written %s." % config_file)

    # --- Hooks, the work folder and its repos ------------------------------------
    write_hooks(root)
    if (root / ".git").exists():
        apply_identity(root, cfg)
        install_hooks(root, root)
        apply_ssh(root, cfg)
        info("Identity, hooks and SSH applied to the work folder.")
    repos = list_repos(root)
    for repo_dir in repos:
        apply_identity(repo_dir, cfg)
        install_hooks(root, repo_dir)
        apply_ssh(repo_dir, cfg)
    info("Identity, hooks and SSH applied to %d repo(s) in repos/." % len(repos))

    # --- Result ----------------------------------------------------------------
    info("\nCredentials:")
    if credstore.available():
        check_credentials(cfg)
    else:
        info("  %s." % credstore.unavailable_reason())

    info("\nDone. Next steps, in your own terminal (not from an agent):")
    info("  itm credentials set github-pat   the token for the GitHub API")
    if protocol == "ssh" and system_ssh() and sys.platform == "win32":
        info("  and, for git over SSH, in PowerShell:")
        info("    as administrator: Get-Service ssh-agent | Set-Service -StartupType Automatic; "
             "Start-Service ssh-agent")
        info("    ssh-add $HOME\\.ssh\\id_ed25519   loads your key into the agent once")
    elif protocol == "ssh":
        info("  and, for git over SSH, an ssh-agent in your session with your key loaded")
    info("  itm credentials verify           checks that everything authenticates")
    info("  itm doctor                       the overall state")
    info("\nThen open your agent in %s: the rules it reads are in AGENTS.md." % root)
    return 0
