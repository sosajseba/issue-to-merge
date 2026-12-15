"""The state of the work folder: identity, tools, credentials, SSH, the
permission settings of its agent, repos, worktrees, the lists of the content
policy, instances of the local environment, the autopilot, locks, the journal and the helper agents and
skills of its agent.

  itm doctor              the full report
  itm doctor --summary    identity and only what needs attention
  itm doctor --fix        also puts identity, hooks and SSH of the repos in
                          order, and moves to SSH the GitHub remotes that are
                          on HTTPS (with git over SSH)
  itm doctor --rules      only the references of the rules (the base ones in
                          .itm/rules/ and the local AGENTS.md, CLAUDE.md and
                          knowledge/) that no longer resolve: a command, an
                          option, a catalog, a setting, a link or a path

The rules report is for the person to read and prune: its findings never
make the exit code fail. A line that is right as it is carries the marker
<!-- itm-rules: ignore -->, and the report lists it as silenced. The full
report says, in one line, how many references no longer resolve.

An agent runs it at the start of a session. It does not reach the network
(that is "itm credentials verify") and never shows the value of a credential
nor the URL of a remote: only whether they are in order. Exits with 1 when
something needs attention.
"""
import os
import platform
import re

from .. import agents, config, credstore, helpers, instances, locks, policy, rulecheck, ssh
from ..autopilot import rounds
from .. import gitutil as git
from ..base import ItmError
from ..github import is_github_remote, repo_slug
from ..hooks import hooks_written, write_hooks
from ..repos import (REPO_NAME_RE, apply_identity, apply_ssh, display_name, hooks_state, identity_state,
                     install_hooks, list_repos, same_path, ssh_state, worktree_of, worktrees, worktrees_dir)
from . import read
from .pdf import find_pdftotext

AGENT_CMD = "Get-Service ssh-agent | Set-Service -StartupType Automatic; Start-Service ssh-agent"
PENDING_IMPROVEMENT = re.compile(r"^- Status: *(proposed|accepted)", re.IGNORECASE | re.MULTILINE)


def configure(parser):
    parser.add_argument("--summary", action="store_true", help="only what needs attention")
    parser.add_argument("--fix", action="store_true", help="fix identity, hooks, SSH and remotes")
    parser.add_argument("--rules", action="store_true",
                        help="only the references of the rules that no longer resolve (a report, exit 0)")


class Report:
    def __init__(self, summary):
        self.summary = summary
        self.attention = 0
        self.mark = 0
        self.notes = 0

    def flag(self, text):
        print("  [!!]  %s" % text)
        self.attention += 1

    def ok(self, text):
        if not self.summary:
            print("  [OK]  %s" % text)

    def note(self, text):
        print("  [..]  %s" % text)
        self.notes += 1

    def section(self, title):
        print("\n" + title)
        self.mark, self.notes = self.attention, 0

    def section_end(self):
        # In summary mode, a section without problems or notes is one line.
        if self.summary and self.attention == self.mark and self.notes == 0:
            print("  in order")


def remote_protocol(repo_dir):
    """"https", "ssh" or None (no origin, or not GitHub). The URL is read in
    here and never printed."""
    url = git.out(["-C", repo_dir, "config", "--get", "remote.origin.url"]) or ""
    if not is_github_remote(repo_dir):
        return None
    return "https" if url.startswith("https://") else "ssh"


def remote_to_ssh(repo_dir):
    """Move to SSH an origin on GitHub that is on HTTPS. The old URL is read in
    here and never printed. False if it cannot be done safely."""
    if remote_protocol(repo_dir) != "https":
        return False
    try:
        owner, name = repo_slug(repo_dir)
    except ItmError:
        return False
    if not config.OWNER_RE.match(owner) or not REPO_NAME_RE.match(name) or name in (".", ".."):
        return False
    git.must(["-C", repo_dir, "remote", "set-url", "origin", "git@github.com:%s/%s.git" % (owner, name)])
    return True


def repo_issues(root, repo_dir, cfg, fix):
    """(problems, fixed) of a repo: identity, hooks, SSH and protocol of the
    remote. With fix, what can be fixed is fixed."""
    problems = []
    identity, hooks, ssh_cfg = identity_state(repo_dir, cfg), hooks_state(root, repo_dir), ssh_state(repo_dir, cfg)
    if identity != "ok":
        problems.append("identity " + identity)
    if hooks != "ok":
        problems.append("hooks " + hooks)
    if ssh_cfg == "missing":
        problems.append("no SSH command")
    https = cfg.git_protocol == "ssh" and remote_protocol(repo_dir) == "https"
    if https:
        problems.append("remote on HTTPS")
    if not fix or not problems:
        return problems, []
    apply_identity(repo_dir, cfg)
    install_hooks(root, repo_dir)
    apply_ssh(repo_dir, cfg)
    if https and not remote_to_ssh(repo_dir):
        return ["remote on HTTPS that could not be moved to SSH (left as it is)"], problems[:-1]
    return [], problems


def check_ssh(report, status=None):
    """The state of the agent, without network."""
    status = status if status is not None else ssh.agent_status()
    if not ssh.windows():
        if not status["openssh"]:
            report.flag("there is no ssh on the PATH: the person installs the OpenSSH client")
            return
        report.ok("system ssh")
        if not status["running"]:
            report.flag("there is no ssh-agent in this session (SSH_AUTH_SOCK). The person starts one and loads "
                        "their key")
            return
        report.ok("ssh-agent of the session")
        if status["keys"]:
            report.ok("%d key(s) in the agent" % status["keys"])
        else:
            # ssh can find a key in ~/.ssh without the agent (one without a
            # passphrase, or the one in ~/.ssh/config): git pushes anyway, and
            # the doctor, without network, cannot see it.
            report.note("the agent has no keys; if itm credentials verify authenticates, ssh uses the key "
                        "without the agent and nothing is needed. If it does not, the person loads theirs in "
                        "their terminal: ssh-add ~/.ssh/id_ed25519")
        return
    if not status["openssh"]:
        report.flag("Windows' OpenSSH is missing: add it in Settings > System > Optional features > OpenSSH Client")
        return
    report.ok("Windows' OpenSSH")
    if not status["running"]:
        report.flag("Windows' ssh-agent is not running. The person enables it in PowerShell as administrator: "
                    + AGENT_CMD)
        return
    if status["start"] == "AUTO_START":
        report.ok("ssh-agent running, with automatic start")
    else:
        report.flag("the ssh-agent is running but starts by hand: after a reboot it will not be there. The person "
                    "makes it automatic in PowerShell as administrator: " + AGENT_CMD)
    if status["keys"]:
        report.ok("%d key(s) in the agent" % status["keys"])
    else:
        report.flag("the agent has no keys. The person loads theirs in PowerShell: ssh-add $HOME\\.ssh\\id_ed25519")


def check_worktrees(report, root, repos):
    """The worktrees per issue (repos/.wt/): each with its branch, and whether
    it has changes. Flags those git has registered without a folder, and the
    folders of repos/.wt/ that belong to no worktree."""
    active, known = [], []
    folder = worktrees_dir(root)
    for repo_dir in repos:
        for w in worktrees(repo_dir):
            if not same_path(w["path"].parent, folder):
                continue
            known.append(w["path"])
            if w["prunable"]:
                report.flag("worktree %s: its folder is gone. If nothing is left there: git -C %s worktree prune"
                            % (w["path"].name, repo_dir.name))
                continue
            name = display_name(root, w["path"]) if worktree_of(root, w["path"]) else w["path"].name
            dirty = bool(git.out(["-C", w["path"], "status", "--porcelain"]))
            active.append("%s (%s%s)" % (name, w["branch"] or "detached HEAD", ", with changes" if dirty else ""))
    if active:
        report.note("%d worktree(s) per issue: %s" % (len(active), "; ".join(active)))
    if folder.is_dir():
        for sub in sorted(d for d in folder.iterdir() if d.is_dir()):
            if not any(same_path(sub, k) for k in known):
                report.flag("repos/%s/%s is not a worktree of any repo: check it by hand." % (folder.name, sub.name))


def check_agent_settings(report, root, cfg):
    """The permission settings of a manual session of the work folder's agent
    (ITM_AGENT): missing, unreadable, an entry of deny or ask that is not
    there, or a denied entry that is also allowed. An agent without settings
    is unprotected: said, not skipped."""
    name = helpers.agent_name(cfg)
    cls = agents.ADAPTERS.get(name) if name != "none" else None
    adapter = cls() if cls is not None else None
    path = adapter.manual_settings_path(root) if adapter is not None else None
    if path is None and adapter is not None and adapter.manual_launcher:
        report.ok("%s: a manual session opens with `%s`, which gives it its protection" % (name, adapter.manual_launcher))
        for note in adapter.manual_notes():
            report.note("%s: %s" % (name, note))
        return
    if path is None:
        report.note("%s: the agent has no permission settings; its manual sessions are unprotected" % name)
        return
    for note in adapter.manual_notes():
        report.note("%s: %s" % (name, note))
    problems = adapter.manual_settings_problems(root)
    if problems:
        report.flag("%s: %s. itm init adds what is missing and keeps your entries" % (name, "; ".join(problems)))
    else:
        report.ok("%s: %s denies, asks and allows what issue-to-merge sets"
                  % (name, os.path.relpath(str(path), str(root)).replace(os.sep, "/")))


def check_models(report, root):
    """catalog/models.tsv: a malformed row is flagged with its line (the
    autopilot launches nothing until it is fixed); without the file, the
    levels and efforts of the base rules hold."""
    try:
        catalog = agents.load_models(root)
    except ItmError as error:
        report.flag("%s (the autopilot launches nothing until it is fixed)" % error)
        return
    if catalog is None:
        report.ok("no %s: the levels and efforts of the base rules" % agents.MODELS_CATALOG)
    else:
        report.ok("%s: %d level(s) and %d request type(s)" % (agents.MODELS_CATALOG, len(catalog.levels),
                                                             len(catalog.requests)))


def check_policy_lists(report, root):
    """catalog/leak-phrases.tsv: a malformed row is flagged with its line (the
    hooks refuse every commit until it is fixed)."""
    try:
        extra = policy.load_leak_phrases(root)
    except ValueError as error:
        report.flag("%s (the hooks refuse every commit until it is fixed)" % error)
        return
    if extra:
        report.ok("%s: %d extra leak phrase(s)" % (policy.LEAK_PHRASES, len(extra)))
    else:
        report.ok("no extra leak phrases: only the base ones")


def check_config_names(report, root):
    """catalog/config-names.tsv: a malformed row is flagged with its line
    (itm read refuses until it is fixed)."""
    try:
        names = read.load_config_names(root)
    except ItmError as error:
        report.flag("%s (itm read refuses until it is fixed)" % error)
        return
    if names:
        report.ok("%s: %d extra configuration name(s)" % (read.CONFIG_NAMES, len(names)))


def check_instances(report, root):
    """The declarations of catalog/instances.tsv and the reservations: a
    malformed declaration, a reservation that does not make sense or one
    whose worktree is gone are flagged."""
    try:
        declared = instances.load(root)
    except ItmError as error:
        report.flag("%s (every command that uses instances refuses until it is fixed)" % error)
        declared = None
    rows = instances.reservations(root)
    if declared is not None and declared:
        report.ok("%d repo(s) with instances in %s: %s" % (len(declared), instances.DECLARATIONS,
                                                            ", ".join(sorted(declared))))
    for repo, n, copy, state, path in rows:
        if copy is None:
            report.flag("%s does not make sense: it reserves nothing. Check it and delete it." % path)
        elif not instances.alive(root, copy):
            report.flag("%s %d: %s is gone; its instance may be left. The next reservation takes the number back "
                        "(and starts with a --remove)." % (repo, n, copy))
        else:
            report.note("%s %d: %s, %s" % (repo, n, copy, state))


def unpushed(report, path, label):
    """Local commits not yet on the remote (without a fetch). Not a problem in
    itself: it is what to push before moving to another machine."""
    if not (path / ".git").exists():
        return
    if not git.ok(["-C", path, "rev-parse", "--quiet", "--verify", "@{upstream}"]):
        if not report.summary:
            print("  [--]  %s has no remote branch" % label)
        return
    ahead = git.out(["-C", path, "rev-list", "--count", "@{upstream}..HEAD"]) or "0"
    dirty = len((git.out(["-C", path, "status", "--porcelain"]) or "").splitlines())
    ahead = int(ahead) if ahead.isdigit() else 0
    if ahead or dirty:
        report.note("%s: %d commit(s) not pushed, %d file(s) not committed" % (label, ahead, dirty))
    else:
        report.ok("%s up to date with its remote (as of the last fetch)" % label)


HELPER_STATES = {
    helpers.MISSING: "missing: itm init installs it",
    helpers.OUTDATED: "from an older version: itm init updates it",
}


def check_helpers(report, root, cfg):
    """What is installed of the helper agents and skills of the work folder's
    agent. An agent without support is reported, not flagged: its session
    does that work itself."""
    try:
        _, rows, reason = helpers.report(root, cfg)
    except ItmError as error:
        report.flag(str(error))
        return
    if reason:
        report.note(reason)
        return
    for rel, current in rows:
        if current == helpers.CURRENT:
            report.ok("%s installed" % rel)
        elif current == helpers.EDITED:
            report.ok("%s installed, edited by you (itm init keeps it)" % rel)
        else:
            report.note("%s %s" % (rel, HELPER_STATES[current]))


def pending_improvements(root):
    """How many improvements in journal/improvements/ wait for a decision or
    a pull request."""
    count = 0
    for entry in sorted((root / "journal" / "improvements").glob("*.md")):
        try:
            text = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if PENDING_IMPROVEMENT.search(text):
            count += 1
    return count


def check_rules(report, root):
    try:
        base, local = rulecheck.check_work_folder(root)
    except Exception as error:  # noqa: BLE001 - a report, it never stops the doctor
        report.note("the rules could not be checked: %s" % error)
        return
    count = len(base.findings) + len(local.findings)
    if count:
        report.note("%d reference(s) in the rules no longer resolve: itm doctor --rules" % count)
    else:
        report.ok("every command, option, catalog, setting, link and path they name resolves")


def rules_report(root):
    try:
        base, local = rulecheck.check_work_folder(root)
    except ItmError:
        raise
    except Exception as error:  # noqa: BLE001 - said in one line, not a traceback
        raise ItmError("the rules could not be checked: %s" % error)
    print("Work folder: %s\n" % root)
    rulecheck.print_report("Base rules (.itm/rules/: a stale one is refreshed with itm init)", base)
    print()
    rulecheck.print_report("Local rules (AGENTS.md, CLAUDE.md, knowledge/)", local)
    count = len(base.findings) + len(local.findings)
    print()
    if count:
        print("%d reference(s) no longer resolve: fix or remove each rule, or mark the line with %s"
              % (count, rulecheck.MARKER))
    else:
        print("Every reference resolves.")
    return 0


def execute(args):
    root = config.require_root()
    if args.rules:
        return rules_report(root)
    cfg = config.load(root)
    report = Report(args.summary)
    present = config.config_present(cfg)
    print("Work folder: %s\n" % root)

    print("Identity (%s)" % config.CONFIG_FILE)
    if present:
        print("  git        : %s <%s>" % (cfg.git_name or "(no name)", cfg.git_email))
        print("  github     : %s, git over %s" % (cfg.github_owner or "(no account)", cfg.git_protocol.upper()))
        if not cfg.github_owner:
            report.flag("ITM_GITHUB_OWNER is missing: the person sets it with itm setup --github <account>.")
        elif not config.OWNER_RE.match(cfg.github_owner):
            report.flag("ITM_GITHUB_OWNER is not a valid GitHub account: the person fixes it with itm setup.")
        print("  store      : prefix %s" % cfg.credstore_prefix)
        if cfg.no_revoke_check:
            print("  git network: without the TLS revocation check (ITM_GIT_NO_REVOKE_CHECK=1)")
    else:
        report.flag("there is no identity configured. The person runs itm setup; do not fill it in yourself.")

    report.section("Tools")
    report.ok("python %s" % platform.python_version())
    version = git.out(["--version"])
    if version:
        report.ok(version.replace("git version ", "git "))
    else:
        report.flag("git was not found")
    if find_pdftotext():
        report.ok("pdftotext (itm pdf)")
    else:
        report.note("no pdftotext: itm pdf cannot read PDFs (it comes with Git for Windows and with poppler-utils)")
    report.section_end()

    report.section("Credentials")
    if credstore.available():
        for name in credstore.KNOWN_SECRETS:
            try:
                exists = credstore.secret_exists(name, cfg)
            except ItmError as error:
                report.flag("%s could not be checked: %s" % (name, error))
                continue
            if exists:
                report.ok(name)
            else:
                report.flag("%s is missing. The person loads it in their own terminal: itm credentials set %s"
                            % (name, name))
    else:
        report.flag(credstore.unavailable_reason())
    report.section_end()

    if cfg.git_protocol == "ssh":
        agent = "Windows' agent" if ssh.windows() else "the ssh-agent of the session"
        report.section("SSH (git with %s; itm credentials verify tries the key against GitHub)" % agent)
        check_ssh(report)
        report.section_end()

    if present and args.fix:
        write_hooks(root)
    report.section("Hooks and the work folder")
    if present and not hooks_written(root):
        report.flag("the hooks are not written in .itm/hooks/. Fix it with: itm doctor --fix")
    if (root / ".git").exists() and present:
        problems, fixed = repo_issues(root, root, cfg, args.fix)
        if fixed:
            print("  [fix] work folder: %s" % "; ".join(fixed))
        if problems:
            report.flag("work folder: %s. Fix it with: itm doctor --fix" % "; ".join(problems))
        elif not fixed:
            report.ok("work folder: identity, hooks and SSH")
    elif not (root / ".git").exists():
        report.ok("the work folder is not a git repository")
    report.section_end()

    report.section("Agent permissions (manual sessions)")
    check_agent_settings(report, root, cfg)
    report.section_end()

    report.section("Repos")
    repos = list_repos(root)
    print("  %d cloned" % len(repos))
    start = report.attention
    for repo_dir in repos:
        problems, fixed = repo_issues(root, repo_dir, cfg, args.fix) if present else ([], [])
        if not git.ok(["-C", repo_dir, "symbolic-ref", "--quiet", "HEAD"]):
            problems.append("detached HEAD")
        if fixed:
            print("  [fix] %-40s %s" % (repo_dir.name, "; ".join(fixed)))
        if problems:
            report.flag("%-40s %s" % (repo_dir.name, "; ".join(problems)))
        elif not fixed:
            report.ok("%-40s %s" % (repo_dir.name, git.out(["-C", repo_dir, "symbolic-ref", "--quiet", "--short",
                                                              "HEAD"])))
    if not args.fix and report.attention > start and present:
        print("  Identity, hooks, SSH and remotes are fixed with: itm doctor --fix")
    check_worktrees(report, root, repos)
    report.section_end()

    report.section("Content policy (%s)" % policy.LEAK_PHRASES)
    check_policy_lists(report, root)
    check_config_names(report, root)
    report.section_end()

    report.section("Models of the autopilot (%s)" % agents.MODELS_CATALOG)
    check_models(report, root)
    report.section_end()

    report.section("Instances (.itm/instances/)")
    check_instances(report, root)
    report.section_end()

    autopilot = rounds.doctor_line(root)
    if autopilot is not None:
        report.section("Autopilot (itm autopilot status, summary)")
        try:
            text, attention = autopilot
        except (TypeError, ValueError):
            text, attention = "autopilot: its state could not be read", True
        (report.flag if attention else report.note)(text)
        report.section_end()

    report.section("Locks (.itm/locks/)")
    for lock, text in locks.taken(root):
        report.note("%s: held now (%s)" % (lock.name, text))
    report.section_end()

    report.section("Journal")
    if (root / "journal").is_dir():
        report.ok("journal/ present")
        pending = pending_improvements(root)
        if pending:
            report.note("%d improvement(s) proposed or accepted without a pull request (journal/improvements/)"
                        % pending)
    else:
        report.note("there is no journal/: itm init creates it")
    report.section_end()

    report.section("Rules (itm doctor --rules)")
    check_rules(report, root)
    report.section_end()

    report.section("Helper agents and skills (%s=%s)" % (helpers.AGENT_VARIABLE, helpers.agent_name(cfg)))
    check_helpers(report, root, cfg)
    report.section_end()

    report.section("Sync")
    unpushed(report, root, "work folder")
    report.section_end()

    print()
    if report.attention:
        print("%d item(s) need attention." % report.attention)
        return 1
    print("Everything in order.")
    return 0
