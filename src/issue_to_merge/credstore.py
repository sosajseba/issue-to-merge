"""The credential store: secrets encrypted by the operating system.

On Windows, each secret is a generic credential "<ITM_CREDSTORE_PREFIX>:<name>"
in the Credential Manager, encrypted with the user's DPAPI key. It can be seen
and removed in "Credential Manager" > "Windows Credentials".

On Linux, each secret is a file
~/.config/itm/<ITM_CREDSTORE_PREFIX>/<name>.cred encrypted with
"systemd-creds --user" (systemd 256 or newer): the key is the host's or the
TPM's, and the file is bound to this user on this machine. Copied to another
one, it does not decrypt. Without systemd-creds, or without its --user
option, the store does not work: a secret is never stored in clear.

On macOS, each secret is a generic password in the user's default Keychain
(the login one), with the service "<ITM_CREDSTORE_PREFIX>:<name>", stored and
read with the system's "security" tool. The value reaches "security" through
its standard input (its interactive mode), never as an argument, so it does
not show in the list of processes. It can be seen and removed in the
"Keychain Access" app.

In the three cases only this account on this machine can get it back, and it
never touches a working tree.

On purpose there is no command that prints a secret: the consumers (the
GitHub API client) read it with read_secret inside their own process. That way
an agent has no "get" at hand that would dump the value into its transcript.
"""
import ctypes
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .base import ItmError

# The declared inventory. Adding a name here is the only way to enable one:
# the inventory is versioned, the values are not.
KNOWN_SECRETS = ("github-pat",)

# The text goes between parentheses and on its own line: "<name>": "<long
# text>" has the shape of a credential and the credential control stops it.
DESCRIPTIONS = {
    "github-pat": (
        "GitHub token for the API (pull requests, reviews, issues, the catalog), with access to the "
        "repos of {owner}. Fine-grained: Metadata and Contents read-only, Pull requests and Issues "
        "read and write. Classic: only the repo scope (or public_repo if everything is public). No "
        "workflow, admin or delete: code is pushed with the git credential, not with this token."
    ),
}

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CRED_MAX_BLOB = 2560
ERROR_NOT_FOUND = 1168


def description(name, cfg):
    return DESCRIPTIONS.get(name, "(no description)").format(owner=cfg.github_owner or "your account")


def require_known(name):
    if name not in KNOWN_SECRETS:
        raise ItmError('The secret "%s" is not in the inventory (%s).' % (name, ", ".join(KNOWN_SECRETS)))


def _windows():
    return sys.platform == "win32"


def _macos():
    return sys.platform == "darwin"


def available():
    if _windows():
        return True
    if _macos():
        return _security() is not None
    return sys.platform.startswith("linux") and _systemd_creds() is not None


def unavailable_reason():
    """Why there is no store on this machine, to show it."""
    if _macos():
        return "the credential store on macOS needs the system's security tool, and it was not found"
    if sys.platform.startswith("linux"):
        return ("the credential store on Linux needs systemd-creds (systemd 256 or newer); "
                "this machine does not have it")
    return ("the credential store works on Windows, on macOS and on Linux with systemd 256+; "
            "this platform has no backend")


def _require_store():
    if not available():
        raise ItmError("There is no credential store: %s." % unavailable_reason())


def _not_loaded(name):
    return ItmError("The secret %s is not loaded. Load it from your own terminal with: itm credentials set %s"
                    % (name, name))


# --- Linux: systemd-creds --user ----------------------------------------------

# The tests set these to use a fake systemd-creds and a temporary folder.
# Nothing else touches them.
SYSTEMD_CREDS = None  # the command as a list; None = the one on the PATH
CRED_DIR = None       # base folder; None = $XDG_CONFIG_HOME/itm or ~/.config/itm

_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def _systemd_creds():
    if SYSTEMD_CREDS is not None:
        return list(SYSTEMD_CREDS)
    exe = shutil.which("systemd-creds")
    return [exe] if exe else None


def _check_prefix(cfg):
    prefix = cfg.credstore_prefix
    if not _NAME.match(prefix) or prefix in (".", ".."):
        raise ItmError("ITM_CREDSTORE_PREFIX only takes letters, digits, dot, hyphen and underscore: %r." % prefix)
    return prefix


def _cred_file(name, cfg):
    prefix = _check_prefix(cfg)
    if CRED_DIR is not None:
        base = Path(CRED_DIR)
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "itm"
    return base / prefix / ("%s.cred" % name)


def _cred_name(name, cfg):
    # The name goes inside the encrypted file: renamed or moved, it does not
    # decrypt as another secret.
    return "%s.%s" % (cfg.credstore_prefix, name)


def _creds_run(args, data=None):
    command = _systemd_creds()
    if command is None:
        raise ItmError("There is no credential store: %s." % unavailable_reason())
    try:
        result = subprocess.run(command + ["--user"] + args, input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ItmError("systemd-creds did not answer: %s" % error)
    return result


def _creds_error(result):
    # The stderr of systemd-creds does not carry the secret; it is cut anyway.
    text = result.stderr.decode("utf-8", "replace").strip().splitlines()
    detail = text[0][:200] if text else "exit code %d" % result.returncode
    if "--user" in detail and ("unrecognized" in detail or "unknown" in detail.lower()):
        detail += " (systemd 256 or newer is needed)"
    return detail


def _linux_exists(name, cfg):
    return _cred_file(name, cfg).is_file()


def _linux_read(name, cfg):
    path = _cred_file(name, cfg)
    if not path.is_file():
        raise _not_loaded(name)
    return _decrypt(name, cfg, path)


def _decrypt(name, cfg, path):
    """The decrypted value, exactly as it was stored."""
    result = _creds_run(["decrypt", "--name=" + _cred_name(name, cfg), str(path), "-"])
    if result.returncode != 0:
        raise ItmError("%s could not be decrypted: %s" % (name, _creds_error(result)))
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise ItmError("%s could not be decrypted: the content is not UTF-8 text." % name)


def _linux_write(name, value, cfg):
    path = _cred_file(name, cfg)
    # The folders and the file are born for this user only: the umask is set
    # while they are created, and then the permissions are forced in case they
    # already existed.
    previous = os.umask(0o077)
    temporary = path.with_name(path.name + ".new")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(str(path.parent), 0o700)
        if temporary.exists():
            temporary.unlink()
        result = _creds_run(["encrypt", "--name=" + _cred_name(name, cfg), "-", str(temporary)],
                            data=value.encode("utf-8"))
        if result.returncode != 0 or not temporary.is_file():
            raise ItmError("%s could not be stored: %s" % (name, _creds_error(result)))
        os.chmod(str(temporary), 0o600)
        # It must decrypt to the same value before it replaces the previous one.
        try:
            same = _decrypt(name, cfg, temporary) == value
        except ItmError:
            same = False
        if not same:
            raise ItmError("%s could not be stored: the encrypted file could not be read back." % name)
        os.replace(str(temporary), str(path))
    finally:
        os.umask(previous)
        # If something stopped before the replace (an error, a Ctrl+C), the
        # temporary file does not stay. It is encrypted, but it has no reason
        # to stay.
        if temporary.exists():
            temporary.unlink()


def _linux_remove(name, cfg):
    path = _cred_file(name, cfg)
    if not path.is_file():
        return False
    path.unlink()
    return True


# --- macOS: the Keychain, with security ----------------------------------------

# The tests set these to use a fake security, or the real one against a
# temporary keychain. Nothing else touches them.
SECURITY = None   # the command as a list; None = /usr/bin/security or the one on the PATH
KEYCHAIN = None   # path of a keychain; None = the user's default one (login)
SECURITY_DEFAULT = "/usr/bin/security"

# The exit code of security when the item is not there (errSecItemNotFound).
SECURITY_NOT_FOUND = 44

# What a word of the interactive line of security keeps as it is: printable
# ASCII without spaces, quotes or backslashes, which that line splits on or
# unescapes. A GitHub token never has them.
_LINE_WORD = re.compile(r"^[!#-&(-\[\]-~]+$")


def _security():
    if SECURITY is not None:
        return list(SECURITY)
    for exe in (SECURITY_DEFAULT, shutil.which("security")):
        if exe and os.path.isfile(exe):
            return [exe]
    return None


def _security_run(args, data=None):
    command = _security()
    if command is None:
        raise ItmError("There is no credential store: %s." % unavailable_reason())
    try:
        return subprocess.run(command + args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ItmError("security did not answer: %s" % error)


def _item(name, cfg):
    """The account, the service and, in the tests, the keychain."""
    return ["-a", name, "-s", _target(name, cfg)], ([KEYCHAIN] if KEYCHAIN is not None else [])


def _security_code(result):
    # Only the code: what security writes on an error is not shown.
    return "security ended with code %d" % result.returncode


def _macos_exists(name, cfg):
    item, keychain = _item(name, cfg)
    result = _security_run(["find-generic-password"] + item + keychain)
    if result.returncode == 0:
        return True
    if result.returncode == SECURITY_NOT_FOUND:
        return False
    raise ItmError("%s could not be looked up in the Keychain: %s" % (name, _security_code(result)))


def _macos_read(name, cfg):
    item, keychain = _item(name, cfg)
    result = _security_run(["find-generic-password"] + item + ["-w"] + keychain)
    if result.returncode == SECURITY_NOT_FOUND:
        raise _not_loaded(name)
    if result.returncode != 0:
        raise ItmError("%s could not be read from the Keychain: %s" % (name, _security_code(result)))
    try:
        text = result.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise ItmError("%s could not be read from the Keychain: the content is not UTF-8 text." % name)
    # security ends the password with a newline of its own.
    return text[:-1] if text.endswith("\n") else text


def _macos_write(name, value, cfg):
    # The value goes on the standard input of "security -i", never as an
    # argument: the arguments of a process can be seen by any user of the
    # machine. That line is split on spaces and unescaped, so a value that
    # would not get there as it is is refused before anything is stored.
    if not _LINE_WORD.match(value):
        raise ItmError("%s could not be stored: on macOS the value can only have printable ASCII characters, "
                       "without spaces, quotes or backslashes (a GitHub token never has them)." % name)
    item, keychain = _item(name, cfg)
    for word in item + keychain:
        if not _LINE_WORD.match(word):
            raise ItmError("%s could not be stored: %r cannot go in the line of security." % (name, word))
    line = " ".join(["add-generic-password", "-U"] + item + ["-w", value] + keychain) + "\n"
    _security_run(["-i"], data=line.encode("ascii"))
    # security -i does not always end with an error code when the command in
    # its line fails: what was stored is read back and must be the same.
    try:
        same = _macos_read(name, cfg) == value
    except ItmError:
        same = False
    if not same:
        raise ItmError("%s could not be stored: the Keychain did not give the same value back." % name)


def _macos_remove(name, cfg):
    item, keychain = _item(name, cfg)
    result = _security_run(["delete-generic-password"] + item + keychain)
    if result.returncode == 0:
        return True
    if result.returncode == SECURITY_NOT_FOUND:
        return False
    raise ItmError("%s could not be removed from the Keychain: %s" % (name, _security_code(result)))


# --- Windows: Credential Manager -----------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _CredRead = _advapi32.CredReadW
    _CredRead.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    _CredRead.restype = wintypes.BOOL
    _CredWrite = _advapi32.CredWriteW
    _CredWrite.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
    _CredWrite.restype = wintypes.BOOL
    _CredDelete = _advapi32.CredDeleteW
    _CredDelete.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _CredDelete.restype = wintypes.BOOL
    _CredFree = _advapi32.CredFree
    _CredFree.argtypes = [ctypes.c_void_p]
    _CredFree.restype = None


def _target(name, cfg):
    return "%s:%s" % (_check_prefix(cfg), name)


def secret_exists(name, cfg):
    if not available():
        return False
    if _macos():
        return _macos_exists(name, cfg)
    if not _windows():
        return _linux_exists(name, cfg)
    handle = ctypes.POINTER(_CREDENTIAL)()
    if not _CredRead(_target(name, cfg), CRED_TYPE_GENERIC, 0, ctypes.byref(handle)):
        return False
    _CredFree(handle)
    return True


def read_secret(name, cfg):
    """Internal use: returns the secret to use it inside this process. Never
    show it, and never pass it as an argument to another program."""
    require_known(name)
    _require_store()
    if _macos():
        return _macos_read(name, cfg)
    if not _windows():
        return _linux_read(name, cfg)
    handle = ctypes.POINTER(_CREDENTIAL)()
    if not _CredRead(_target(name, cfg), CRED_TYPE_GENERIC, 0, ctypes.byref(handle)):
        error = ctypes.get_last_error()
        if error == ERROR_NOT_FOUND:
            raise _not_loaded(name)
        raise ItmError("%s could not be read from the store (code %d)." % (name, error))
    try:
        cred = handle.contents
        size = cred.CredentialBlobSize
        if size == 0:
            return ""
        # The blob is UTF-16LE, as the Credential Manager stores text.
        return ctypes.string_at(cred.CredentialBlob, size).decode("utf-16-le")
    finally:
        _CredFree(handle)


def write_secret(name, value, cfg):
    require_known(name)
    _require_store()
    if _macos():
        return _macos_write(name, value, cfg)
    if not _windows():
        return _linux_write(name, value, cfg)
    blob = value.encode("utf-16-le")
    if len(blob) > CRED_MAX_BLOB:
        raise ItmError("The value is over the %d bytes the store takes." % CRED_MAX_BLOB)
    buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIAL()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = _target(name, cfg)
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = os.environ.get("USERNAME", "")
    try:
        if not _CredWrite(ctypes.byref(cred), 0):
            raise ItmError("%s could not be stored (code %d)." % (name, ctypes.get_last_error()))
    finally:
        # The buffer is cleared before it is released, so the secret does not
        # stay in freed memory of the process.
        ctypes.memset(buffer, 0, len(blob))


def remove_secret(name, cfg):
    """True if it was removed, False if it did not exist."""
    require_known(name)
    _require_store()
    if _macos():
        return _macos_remove(name, cfg)
    if not _windows():
        return _linux_remove(name, cfg)
    if _CredDelete(_target(name, cfg), CRED_TYPE_GENERIC, 0):
        return True
    error = ctypes.get_last_error()
    if error == ERROR_NOT_FOUND:
        return False
    raise ItmError("%s could not be removed (code %d)." % (name, error))
