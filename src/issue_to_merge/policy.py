"""The content policy: the single source of the patterns that the git hooks,
the commands that publish a text (pull request, review, issue, comment) and
the audit of a whole repo use.

Naming agents or AI is allowed everywhere: using agents is not hidden. What
the policy controls:

  credentials        (SECRET_*): always, in any file, message or published
                     text. A finding is never printed: only where it is.
  work folder leaks  (LEAK_*): phrases that name the work folder as the parent
                     repo, and its local path on the machine.
  agent paths        (AGENT_PATH_REGEX): a NEW agent configuration file
                     (AGENTS.md, CLAUDE.md, .claude/...) in a repo of the work
                     folder: the one of the work folder is not copied there.
                     One the repo already versioned can be edited, because the
                     control only looks at additions.

The hooks look at what is added: new paths, added lines and messages.
Content that other people wrote earlier never blocks a commit; the audit
command is the one that reviews a whole repo.

Profiles per repo (catalog/profiles.tsv in the work folder): a repo whose
subject is agents (profile "agents": a tool to work with them) may version
AGENTS.md, CLAUDE.md or .claude/ and has, in its contents and paths, the
controls of the work folder itself. Credentials and local paths stay
controlled. The list fails closed: a malformed row is an error, not one row
less.

Extra leak phrases (catalog/leak-phrases.tsv in the work folder, optional):
phrases that leak the same as the base ones in other words (another
language, a name of the work folder). They only add: the base phrases stay,
and they apply wherever those apply. A malformed list fails closed too.
"""
import re
from dataclasses import dataclass
from pathlib import Path

from .base import ItmError

# Same as [^[:alnum:]] in grep with a UTF-8 locale: anything that is not a
# letter (accented ones included) or a digit.
NA = r"[\W_]"

LEAK_FIXED = [
    "parent repo", "root repo", "parent workspace", "workspace root",
    "parent work folder", "work folder root",
]

# Agent configuration paths. A NEW file with one of these paths is blocked in
# a repo of the work folder; one the repo already versioned can be edited.
AGENT_PATH_REGEX = (
    r"(^|/)(agents|claude|gemini|skill)\.md$"
    r"|(^|/)\.(claude|codex|grok|agents|cursor|aider|gemini|windsurf|continue)(/|$)"
    r"|(^|/)\.github/(copilot-instructions\.md|instructions|prompts|chatmodes|agents)(/|$)"
    r"|(^|/)\.(cursorrules|windsurfrules)$"
)
# A folder of secret data: blocked with any profile.
SECRET_PATH_REGEX = r"(^|/)secret-data(/|$)"

# Credentials. Matches are filtered against SECRET_PLACEHOLDER so examples and
# templates ("ghp_XXXX..." in a sample file) do not block.
SECRET_PATTERNS = [
    r"gh[pousr]_[A-Za-z0-9]{36}",
    r"github_pat_[A-Za-z0-9_]{22,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(^|%s)(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|client[_-]?secret|password|passwd|secret|pat|token)"
    r"[\"']?\s*[:=]\s*[\"'][^\"']{16,}[\"']" % NA,
    r"(accountkey|sharedaccesskey)=[A-Za-z0-9+/=]{20,}",
    r"://[^/\s:@]+:[^/\s:@]+@",
    r"bearer\s+[A-Za-z0-9._~+/=-]{20,}",
]
SECRET_PLACEHOLDER = r"x{4,}|<[^>]+>|change|todo|placeholder|example|redact|your[-_]|0{6,}|dummy|sample"

# Generated files whose content is not scanned (their path is). They carry
# third-party metadata that raises false positives; the real dependencies are
# in the manifest.
EXEMPT_BASENAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "packages.lock.json"}

# Markers in the text that the hooks build from git: a commit message starts
# after "ITMMSG <sha>", and the hunks of a commit after "ITMCOMMIT <sha>".
MESSAGE_MARKER = "ITMMSG "
COMMIT_MARKER = "ITMCOMMIT "

_PLACEHOLDER_RE = re.compile(SECRET_PLACEHOLDER)
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+$")


# The control profiles per repo, relative to the work folder, and the ones
# that exist.
PROFILES = "catalog/profiles.tsv"
PROFILE_AGENTS = "agents"
VALID_PROFILES = (PROFILE_AGENTS,)


def load_profiles(root):
    """{repo: profile} from catalog/profiles.tsv: three columns separated by
    TAB (repo, profile and reason), with comments (#) and blank lines. Without
    the file, none. Fails closed (ValueError): a row without its three
    columns, without a reason, with a repo that is not a name, with a profile
    that does not exist or with a repeated repo."""
    path = Path(root) / PROFILES
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError("%s cannot be read: %s" % (PROFILES, error))
    table = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) != 3 or not all(cols):
            raise ValueError("%s:%d: three columns separated by TAB are required: repo, profile and reason"
                             % (PROFILES, number))
        repo, profile, _ = cols
        if not _REPO_RE.match(repo) or repo in (".", ".."):
            raise ValueError("%s:%d: %r is not a repo name" % (PROFILES, number, repo))
        if profile not in VALID_PROFILES:
            raise ValueError("%s:%d: %r is not a profile: the ones that exist are %s"
                             % (PROFILES, number, profile, ", ".join(VALID_PROFILES)))
        if repo in table:
            raise ValueError("%s:%d: %r already has its profile above" % (PROFILES, number, repo))
        table[repo] = profile
    return table


# The extra leak phrases, relative to the work folder. A phrase shorter than
# this would match almost any text: it is refused, not loaded.
LEAK_PHRASES = "catalog/leak-phrases.tsv"
LEAK_PHRASE_MIN = 4


def load_leak_phrases(root):
    """The extra leak phrases (lower case) from catalog/leak-phrases.tsv: two
    columns separated by TAB (phrase and reason), with comments (#) and blank
    lines. Without the file, none. Fails closed (ValueError, naming the line):
    a row without its two columns, without a reason, with a phrase shorter
    than LEAK_PHRASE_MIN characters or with a repeated phrase."""
    path = Path(root) / LEAK_PHRASES
    if not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError("%s cannot be read: %s" % (LEAK_PHRASES, error))
    phrases = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) != 2 or not all(cols):
            raise ValueError("%s:%d: two columns separated by TAB are required: phrase and reason"
                             % (LEAK_PHRASES, number))
        phrase = cols[0].lower()
        if len(phrase) < LEAK_PHRASE_MIN:
            raise ValueError("%s:%d: %r is too short: a phrase has at least %d characters"
                             % (LEAK_PHRASES, number, cols[0], LEAK_PHRASE_MIN))
        if phrase in phrases:
            raise ValueError("%s:%d: %r is already above" % (LEAK_PHRASES, number, cols[0]))
        phrases.append(phrase)
    return phrases


def is_exempt(path):
    return path.rsplit("/", 1)[-1] in EXEMPT_BASENAMES


def is_placeholder(line):
    return bool(_PLACEHOLDER_RE.search(line.lower()))


def is_truncated(line, regex):
    """Every credential in the line is a truncated example: it has an ellipsis
    inside what matches ("resource_metadata=..."). A cut value is no
    credential. It looks at each match, not at the line: a whole token next to
    an ellipsis somewhere else, or followed by one, is still a finding."""
    matches = list(regex.finditer(line))
    return bool(matches) and all("..." in m.group(0) or "…" in m.group(0) for m in matches)


@dataclass
class Checks:
    """Which families are checked. All of them by default. The hooks adjust
    them per repo: the work folder versions its own agent configuration and
    names itself."""
    leak_phrases: bool = True
    root_path: bool = True
    # New agent configuration paths (only paths are checked for these).
    agent_paths: bool = True
    secrets: bool = True


def checks_for_profile(profile):
    """The families of a repo with that profile (None: no profile). The
    "agents" profile has the controls of the work folder in contents and
    paths: no leak phrases and no agent paths; credentials, the secret data
    folder and the local path stay."""
    if profile is None:
        return Checks()
    if profile == PROFILE_AGENTS:
        return Checks(leak_phrases=False, agent_paths=False)
    raise ValueError("%r is not a profile" % profile)


# --- The sample -------------------------------------------------------------

class Sample:
    """Lines to scan, each with its origin (path, commit or message) and its
    real line number."""

    def __init__(self):
        self.entries = []

    def add(self, text, label, lineno):
        self.entries.append((text, label, lineno))

    def add_text(self, text, label):
        for number, line in enumerate(text.splitlines(), 1):
            self.add(line, label, number)

    def add_messages(self, text):
        """Messages of "git log --format='ITMMSG %H%n%B'"."""
        label, number = "", 0
        for line in text.split("\n"):
            if line.startswith(MESSAGE_MARKER):
                sha = line[len(MESSAGE_MARKER):]
                label, number = "commit message " + sha[:10], 1
                continue
            if label:
                self.add(line, label, number)
                number += 1

    def add_diff(self, text):
        """A unified diff (-U0). A line "ITMCOMMIT <sha>" marks the commit of
        the hunks that follow."""
        commit, label = "", ""
        in_header, skip = False, True
        number = 0
        for line in text.split("\n"):
            if line.startswith(COMMIT_MARKER):
                commit = line[len(COMMIT_MARKER):][:10]
                in_header, skip = False, True
                continue
            if line.startswith("diff --git "):
                in_header, skip = True, True
                continue
            if in_header and line.startswith("+++ "):
                path = line[4:]
                if path.startswith("b/"):
                    path = path[2:]
                if path == "/dev/null" or is_exempt(path):
                    skip = True
                    continue
                label = "%s %s" % (commit, path) if commit else path
                skip = False
                continue
            if line.startswith("@@ "):
                in_header = False
                match = re.search(r"\+(\d+)", line)
                if match:
                    number = int(match.group(1))
                continue
            if in_header:
                continue
            if line.startswith("+"):
                if skip:
                    continue
                self.add(line[1:], label, number)
                number += 1


# --- Scanning ---------------------------------------------------------------

def root_path_patterns(root):
    """The ways the work folder path can appear in a file (with forward
    slashes, backslashes or as Git Bash writes it), lower case."""
    posix = root.as_posix()
    variants = {posix.lower(), str(root).lower()}
    match = re.match(r"^([A-Za-z]):/(.*)$", posix)
    if match:
        variants.add(("/%s/%s" % (match.group(1), match.group(2))).lower())
    return sorted(variants)


class Policy:
    """The scanner for the work folder `root` (a Path or PureWindowsPath).
    With a Path, the extra leak phrases of the work folder are added; a
    malformed list raises ItmError, so nothing is checked without them."""

    def __init__(self, root, max_shown=5):
        self.max_shown = max_shown
        self.leak_phrases = [p.lower() for p in LEAK_FIXED]
        if isinstance(root, Path):
            try:
                extra = load_leak_phrases(root)
            except ValueError as error:
                raise ItmError("%s. Fix the list in the work folder." % error)
            self.leak_phrases += [p for p in extra if p not in self.leak_phrases]
        self.root_paths = root_path_patterns(root)
        self.secret_regex = re.compile("|".join("(?:%s)" % p for p in SECRET_PATTERNS), re.IGNORECASE)
        self.path_regex = re.compile(AGENT_PATH_REGEX, re.IGNORECASE)
        self.secret_path_regex = re.compile(SECRET_PATH_REGEX, re.IGNORECASE)

    def _report(self, kind, hits, secret=False):
        lines, count = [], 0
        for text, label, number in hits:
            if secret:
                if is_placeholder(text) or is_truncated(text, self.secret_regex):
                    continue
                text = "[possible credential, content hidden]"
            if count < self.max_shown:
                lines.append("  %s | %s:%s: %s" % (kind, label, number, text[:160]))
            count += 1
        if count > self.max_shown:
            lines.append("  %s | ... and %d more" % (kind, count - self.max_shown))
        return lines

    def scan(self, sample, checks=None):
        """The findings of a sample, as lines ready to print. Empty = clean."""
        checks = checks or Checks()
        leak, local, secrets = [], [], []
        for text, label, number in sample.entries:
            lower = text.lower()
            hit = (text, label, number)
            if checks.leak_phrases and any(p in lower for p in self.leak_phrases):
                leak.append(hit)
            if checks.root_path and any(p in lower for p in self.root_paths):
                local.append(hit)
            if checks.secrets and self.secret_regex.search(text):
                secrets.append(hit)
        return (self._report("work folder leak", leak)
                + self._report("local path of the work folder", local)
                + self._report("credential", secrets, secret=True))

    def path_hit(self, path, checks=None):
        """The path has something the control refuses, with the families of
        `checks` (all of them by default). The secret data folder is always
        refused."""
        checks = checks or Checks()
        lower = path.lower()
        if self.secret_path_regex.search(path):
            return True
        if checks.root_path and any(p in lower for p in self.root_paths):
            return True
        if checks.leak_phrases and any(p in lower for p in self.leak_phrases):
            return True
        return checks.agent_paths and bool(self.path_regex.search(path))

    def scan_paths(self, paths, checks=None):
        """Forbidden paths (agent configuration, secret data, work folder
        leaks), with the families of `checks` (all of them by default)."""
        found, seen = [], set()
        for path in paths:
            if not path or path in seen:
                continue
            seen.add(path)
            if self.path_hit(path, checks):
                found.append("  forbidden path | " + path)
        return found
