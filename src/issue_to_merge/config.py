"""The work folder and its configuration.

A work folder (created by `itm init`) is marked by `itm.env` at its root. The
configuration is read from two files, lowest priority first:

  itm.env            shared defaults (versioned with the work folder)
  .itm/config.env    identity, GitHub account and personal preferences
                     (local, never versioned)

ITM_* variables in the environment do NOT count: only these two files are
read, so nobody can change the required identity by exporting a variable.
"""
import os
import re
from pathlib import Path

from .base import ItmError

MARKER = "itm.env"
STATE_DIR = ".itm"
CONFIG_FILE = STATE_DIR + "/config.env"

DEFAULT_PREFIX = "itm"
PROTOCOLS = ("ssh", "https")
OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
_ENV_LINE = re.compile(r"^(ITM_[A-Z0-9_]+)=(.*)$")


def find_root(start=None):
    """The work folder that contains `start` (by default the current folder):
    the nearest folder upwards with an itm.env. None if there is none."""
    current = Path(start if start is not None else os.getcwd()).resolve()
    for folder in [current] + list(current.parents):
        if (folder / MARKER).is_file():
            return folder
    return None


def require_root(start=None):
    root = find_root(start)
    if root is None:
        raise ItmError("This is not a work folder (no %s here or above). Create one with: itm init <folder>"
                       % MARKER)
    return root


def read_env_file(path):
    """Read a KEY=value file without running it. Only ITM_* keys are taken and
    nothing is expanded: a Windows path or a value with $ arrives as it is. A
    value between single or double quotes loses its quotes. A file that
    cannot be read is an error, never an empty configuration."""
    values = {}
    path = Path(path)
    if not path.exists():
        return values
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ItmError("%s could not be read: %s" % (path, error))
    for line in text.splitlines():
        line = line.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ENV_LINE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


class Config:
    def __init__(self, values, root=None):
        self.values = values
        self.root = Path(root) if root is not None else None

    def get(self, key, default=""):
        # Like ${VAR:=default}: an empty value counts as missing.
        return self.values.get(key) or default

    @property
    def config_file(self):
        return self.root / CONFIG_FILE if self.root is not None else None

    @property
    def git_email(self):
        return self.get("ITM_GIT_EMAIL")

    @property
    def git_name(self):
        return self.get("ITM_GIT_NAME")

    @property
    def github_owner(self):
        return self.get("ITM_GITHUB_OWNER")

    @property
    def credstore_prefix(self):
        return self.get("ITM_CREDSTORE_PREFIX", DEFAULT_PREFIX)

    @property
    def git_protocol(self):
        """How git talks to GitHub: ssh (the default, through the ssh-agent) or
        https (Git Credential Manager). An unknown value is taken as ssh."""
        value = self.get("ITM_GIT_PROTOCOL", "ssh").lower()
        return value if value in PROTOCOLS else "ssh"

    @property
    def no_revoke_check(self):
        """ITM_GIT_NO_REVOKE_CHECK=1: git's network commands skip the schannel
        revocation check (an antivirus that intercepts TLS breaks it)."""
        return self.get("ITM_GIT_NO_REVOKE_CHECK") == "1"

    @property
    def update_minutes(self):
        return self.get("ITM_UPDATE_MINUTES", "30")


def load(root):
    """The configuration of the work folder `root`."""
    root = Path(root)
    values = {}
    values.update(read_env_file(root / MARKER))
    values.update(read_env_file(root / CONFIG_FILE))
    return Config(values, root)


def config_present(cfg):
    return cfg.config_file is not None and cfg.config_file.is_file() and bool(cfg.git_email)


def require_config(cfg):
    if not config_present(cfg):
        raise ItmError("The work folder has no identity configured (%s). Run itm setup at its root."
                       % (cfg.config_file or CONFIG_FILE))


def require_github_owner(cfg):
    """The GitHub account (or organization) that owns the repos, checked with
    GitHub's format before it goes into a URL or an API query."""
    owner = cfg.github_owner
    if not owner:
        raise ItmError("ITM_GITHUB_OWNER is missing: set it with itm setup --github <account>.")
    if not OWNER_RE.match(owner):
        raise ItmError("ITM_GITHUB_OWNER is not a valid GitHub account name: %s." % owner)
    return owner
