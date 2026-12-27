"""A branch created with git by hand in a repo of the work folder: what the
hook `itm agent-hook git-branch` refuses, naming the `itm branch` to use.

`itm branch` brings the default branch up to date, keeps the task for the
pull request and does not step on another session; a branch made with
`git switch -c` has none of that. This reads the command an agent is about to
run, in Bash or in PowerShell, and finds:

  git switch -c|-C|--create|--force-create|--orphan <new>
  git checkout -b|-B|--orphan <new>
  git branch <new> [<start>], git branch -c|-C|--copy
  git worktree add -b|-B|--orphan <new>

in the folder where git would run (the session's, a `cd` before it, `git
-C`), also after `&&` or `;`, in a subshell or a substitution, and inside
`bash -c "..."`. Moving to a branch that exists, listing, deleting and
renaming go through, and so does a repo that is not of the work folder (a
temporary one).

A folder that cannot be read from the command (a variable set elsewhere) is
refused: it may be a repo of the work folder. It is a guide for an agent that
forgot the rule, not a sandbox: a script file, a git alias or an `update-ref`
is not seen, and the git hooks still control what is committed and pushed.
"""
import os
import re
from pathlib import Path

from . import gitutil as git
from .repos import WORK_FOLDER, branch_example, branch_is_allowed_work, child_of, is_work_folder

# Words before the program that do not change which program it is.
_PREFIXES = ("time", "nohup", "sudo", "doas", "exec", "command", "builtin", "nice", "env", "if", "elif", "while",
             "until", "then", "do", "else", "!", "{")
_ASSIGNMENT = re.compile(r"^(?:\$(?:env:)?)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_VARIABLE = re.compile(r"\$(?:env:)?(?:([A-Za-z_][A-Za-z0-9_]*)|\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\})", re.I)
_HEREDOC = re.compile(r"(<<-?[ \t]*(?:\\|(['\"]))?([A-Za-z_][A-Za-z0-9_.-]*)(?(2)\2)[^\n]*\n)(?:.*?\n)??[ \t]*\3"
                      r"[ \t]*(?=\n|\)|$)", re.S)
# The here-strings of PowerShell: @' ... '@ and @" ... "@.
_HERESTRING = re.compile(r"@(['\"])[ \t]*\r?\n(?:.*?\n)??\1@", re.S)
_PS_ASSIGNMENT = re.compile(r"^\$(?:env:)?([A-Za-z_][A-Za-z0-9_]*)(=.*)?$", re.S | re.I)
_CHANGE_FOLDER = ("cd", "chdir", "pushd", "set-location", "push-location", "sl")
_PUSH, _POP = ("pushd", "push-location"), ("popd", "pop-location")
_BASH = ("bash", "sh", "zsh", "dash", "ksh")
_POWERSHELL = ("powershell", "pwsh")
_DEPTH = 4
# The options of git, before its subcommand, that take the next word.
_GIT_VALUES = ("-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env")
# The options of git branch that list, delete, rename or configure.
_NOT_NEW = ("--list", "--all", "--remotes", "--verbose", "--delete", "--move", "--show-current", "--contains",
            "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format", "--set-upstream-to",
            "--unset-upstream", "--edit-description", "--column")


class Unclosed(Exception):
    """A quote or a substitution that does not close."""


def _closing(text, start, powershell):
    """The index of the `)` that closes what opened just before `start`."""
    escape = "`" if powershell else "\\"
    depth, index = 1, start
    while index < len(text):
        char = text[index]
        if char == escape:
            index += 2
            continue
        if char in "'\"":
            index += 1
            while index < len(text) and text[index] != char:
                index += 2 if text[index] == escape and char == '"' else 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return index
        index += 1
    raise Unclosed()


def events(text, powershell=False):
    """The simple commands of a command, in order: a list of words for each
    one, and "(" and ")" where a subshell or a substitution opens and closes.
    Quotes are taken out, redirections and comments dropped."""
    if powershell:
        text = _HERESTRING.sub("''", text)
    else:
        text = _HEREDOC.sub(lambda found: found.group(1), text)
    escape = "`" if powershell else "\\"
    found, words, word, skip = [], [], None, False
    index = 0

    def end_word():
        nonlocal word, skip
        if word is not None:
            if not skip:
                words.append(word)
            skip = False
        word = None

    def end_command():
        nonlocal words, skip
        end_word()
        skip = False
        if words:
            found.append(words)
        words = []

    def substitution(start):
        """What runs inside $( ), before the command that uses it."""
        end = _closing(text, start, powershell)
        found.append("(")
        found.extend(events(text[start:end], powershell))
        found.append(")")
        return end

    while index < len(text):
        char = text[index]
        if char == escape and index + 1 < len(text):
            if text[index + 1] in "\r\n":  # the line goes on
                index += 3 if text[index + 1:index + 3] == "\r\n" else 2
                continue
            word = (word or "") + text[index + 1]
            index += 2
            continue
        if char == "'":
            end = text.find("'", index + 1)
            if end < 0:
                raise Unclosed()
            word = (word or "") + text[index + 1:end]
            index = end + 1
            continue
        if char == '"':
            word = word or ""
            index += 1
            while index < len(text) and text[index] != '"':
                if text[index] == escape and index + 1 < len(text):
                    # In Bash a backslash stays before any other character.
                    keep = "" if powershell or text[index + 1] in "\"\\$`\n" else escape
                    word += keep + text[index + 1]
                    index += 2
                elif text.startswith("$(", index):
                    end = substitution(index + 2)
                    word += text[index:end + 1]
                    index = end + 1
                else:
                    word += text[index]
                    index += 1
            if index >= len(text):
                raise Unclosed()
            index += 1
            continue
        if text.startswith("$(", index):
            end = substitution(index + 2)
            word = (word or "") + text[index:end + 1]
            index = end + 1
            continue
        if char == "`":  # Bash: the old form of $( )
            end = text.find("`", index + 1)
            if end < 0:
                raise Unclosed()
            found.append("(")
            found.extend(events(text[index + 1:end]))
            found.append(")")
            word = (word or "") + text[index:end + 1]
            index = end + 1
            continue
        if char == "#" and word is None:
            while index < len(text) and text[index] != "\n":
                index += 1
            continue
        if char in "<>" and text[index + 1:index + 2] != "(":
            if word is not None and (word.isdigit() or word == "*"):
                word = None  # the number of a redirection: 2>&1
            end_word()
            while index < len(text) and text[index] in "<>|&-":
                index += 1
            skip = True
            continue
        if char in "()" or (powershell and char in "{}" and text[index - 1:index] != "$"
                            and "${" not in (word or "")):
            end_command()
            if char in "()":
                found.append(char)
        elif char in "\n;&|":
            end_command()
        elif char.isspace():
            end_word()
        else:
            word = (word or "") + char
        index += 1
    end_command()
    return found


def _program(word):
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _long(argument, *options):
    """Whether an argument is one of the long options, whole or shortened as
    git takes them (--creat), with or without =<value>."""
    name = argument.split("=", 1)[0]
    # --force is an option of its own, not a short --force-create.
    return len(name) > 4 and name != "--force" and any(option.startswith(name) for option in options)


def _short(argument, letters):
    return re.match(r"^-[A-Za-z]", argument) is not None and any(letter in argument[1:] for letter in letters)


def _value(arguments, index, letters):
    """The value of the option at `index`: attached (-cname, --create=name)
    or the next word."""
    argument = arguments[index]
    if argument.startswith("--"):
        if "=" in argument:
            return argument.split("=", 1)[1]
    else:
        attached = argument[1 + min(argument[1:].index(letter) for letter in letters if letter in argument[1:]) + 1:]
        if attached:
            return attached
    return arguments[index + 1] if index + 1 < len(arguments) else ""


def new_branch(subcommand, arguments):
    """The name of the branch that a git subcommand would create ("" if it
    does not say), or None if it creates none."""
    if "--" in arguments:
        arguments = arguments[:arguments.index("--")]
    if any(argument in ("-h", "--help") for argument in arguments):
        return None
    creating = {"switch": ("cC", ("--create", "--force-create", "--orphan")),
                "checkout": ("bB", ("--orphan",)),
                "worktree": ("bB", ("--orphan",))}
    if subcommand in creating:
        if subcommand == "worktree" and arguments[:1] != ["add"]:
            return None
        letters, options = creating[subcommand]
        for index, argument in enumerate(arguments):
            if _short(argument, letters) or _long(argument, *options):
                return _value(arguments, index, letters)
        return None
    if subcommand != "branch":
        return None
    names = [argument for argument in arguments if not argument.startswith("-")]
    for argument in arguments:
        if _short(argument, "cC") or _long(argument, "--copy"):
            return names[-1] if names else ""
        if _short(argument, "arvldDmMu") or _long(argument, *_NOT_NEW):
            return None
    return names[0] if names else None


class _Reader:
    """Follows the folder and the variables through the commands."""

    def __init__(self, root, cwd):
        self.root, self.folder = root, Path(cwd)
        self.variables, self.pushed = {}, []
        self.fresh = False  # a git init or clone in the same command

    def expand(self, text):
        def value(found):
            name = found.group(1) or found.group(2)
            if name.upper() == "PWD":
                return found.group(0) if self.folder is None else str(self.folder)
            return self.variables.get(name, os.environ.get(name, found.group(0)))
        return _VARIABLE.sub(value, text)

    def path(self, word, base):
        """The folder a word names, from `base`; None if it cannot be read."""
        text = os.path.expanduser(self.expand(word))
        if "$" in text or "`" in text or "*" in text:
            return None
        if os.name == "nt":
            # Git Bash writes C:\\work as /c/work.
            text = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:/", text)
        if base is None and not os.path.isabs(text):
            return None
        return Path(base or ".", text)

    def read(self, text, powershell, depth=0):
        """The refusal of the first command that creates a branch, or None."""
        if depth > _DEPTH:
            return None
        try:
            steps = events(text, powershell)
        except Unclosed:
            # Not a command this can cut: each line on its own, by words.
            steps = [re.sub(r"[\"'`()]", " ", line).split() for line in re.split(r"[\n;&|]", text)]
        scopes = []
        for step in steps:
            if step == "(":
                scopes.append(self.folder)
            elif step == ")":
                if scopes:
                    self.folder = scopes.pop()
            elif step:
                reason = self.command(step, powershell, depth)
                if reason:
                    return reason
        return None

    def command(self, words, powershell, depth):
        found = _PS_ASSIGNMENT.match(words[0]) if powershell else None
        if found and (found.group(2) or words[1:2] and words[1].startswith("=")):
            # $r = "folder", or $r = git ...: what it runs is a command too.
            value = ([found.group(2)] if found.group(2) else []) + words[1:]
            words = [word for word in [value[0][1:]] + value[1:] if word]
            if len(words) == 1:
                self.variables[found.group(1)] = self.expand(words[0])
            if not words:
                return None
        if words[0] == "export":
            words = words[1:]
        assigned = []
        while words and (_ASSIGNMENT.match(words[0]) or words[0] in _PREFIXES):
            found = _ASSIGNMENT.match(words[0])
            if found:
                assigned.append((found.group(1), self.expand(found.group(2))))
            words = words[1:]
        if not words:
            self.variables.update(assigned)
            return None
        program, arguments = _program(words[0]), words[1:]
        if program == "timeout":  # timeout [options] <duration> <command>
            while arguments and arguments[0].startswith("-"):
                arguments = arguments[2 if arguments[0] in ("-k", "-s") else 1:]
            return self.command(arguments[1:], powershell, depth) if arguments[1:] else None
        if program in _CHANGE_FOLDER:
            names = [word for word in arguments if not re.match(r"^-[A-Za-z-]", word)]
            if program in _PUSH:
                self.pushed.append(self.folder)
            self.folder = None if names[:1] == ["-"] else self.path(names[0] if names else "~", self.folder)
        elif program in _POP:
            self.folder = self.pushed.pop() if self.pushed else None
        elif program in _BASH + _POWERSHELL + ("eval", "cmd", "invoke-expression", "iex"):
            return self.nested(program, arguments, powershell, depth)
        elif program == "git":
            return self.git(arguments)
        return None

    def nested(self, program, arguments, powershell, depth):
        """What a shell runs from its command line: bash -c, eval, pwsh -Command."""
        kept = self.folder
        if program in ("eval", "invoke-expression", "iex"):
            return self.read(" ".join(arguments), powershell, depth + 1)
        for index, argument in enumerate(arguments):
            if program in _BASH and re.match(r"^-[A-Za-z]*c$", argument):
                # All of it: an agent that sends a list of words loses its quotes.
                text, inner = " ".join(arguments[index + 1:]), False
            elif program in _POWERSHELL and re.match(r"^-c(o(m(m(a(nd?)?)?)?)?)?$", argument, re.I):
                text, inner = " ".join(arguments[index + 1:]), True
            elif program == "cmd" and argument.lower() in ("/c", "/k"):
                text, inner = " ".join(arguments[index + 1:]), False
            else:
                continue
            reason = self.read(text, inner, depth + 1)
            self.folder = kept
            return reason
        return None

    def git(self, arguments):
        folder, index = self.folder, 0
        while index < len(arguments) and arguments[index].startswith("-"):
            option = arguments[index]
            if option == "-C" and index + 1 < len(arguments):
                folder = self.path(arguments[index + 1], folder)
                index += 1
            elif option in _GIT_VALUES:
                index += 1
            index += 1
        if index >= len(arguments):
            return None
        subcommand, rest = arguments[index], arguments[index + 1:]
        if subcommand in ("init", "clone"):
            self.fresh = True
            return None
        name = new_branch(subcommand, rest)
        if name is None:
            return None
        return self.refusal(folder, self.expand(name))

    def refusal(self, folder, name):
        """Why a branch is not created by hand in `folder`, or None if it is
        not a repo of the work folder or the branch exists."""
        if self.fresh and (folder is None or not folder.is_dir()):
            return None  # the repo this same command creates
        if folder is None:
            return ("The folder of this git command cannot be read, and a branch of a repo of the work folder is "
                    "created with itm branch: %s. If the repo is not of the work folder, write its folder as it is "
                    "(git -C <folder> ...), without a variable." % branch_example("<repo>", name))
        top = _top(folder)
        if top is None:
            return None
        repo = child_of(self.root, top)
        if repo is None:
            if not is_work_folder(self.root, top):
                return None
            repo = WORK_FOLDER
        if branch_is_allowed_work(name) or re.match(r"^[A-Za-z0-9]", name):
            if git.ok(["-C", top, "show-ref", "--verify", "--quiet", "refs/heads/" + name]):
                return None  # it exists: git answers, and nothing new is created
        return ("A branch of %s is not created with git by hand: itm branch brings the default branch up to date "
                "first and keeps the task for the pull request. Use: %s. With other sessions on the same repo, or "
                "with changes in this copy, add --worktree%s. To move to a branch that exists: git switch <branch>."
                % ("the work folder" if repo == WORK_FOLDER else repo, branch_example(repo, name),
                   "" if repo == WORK_FOLDER else " (the slug then starts with the issue number: feature/<n>-<slug>)"))


def _top(folder):
    """The root of the git repo that contains `folder`, or None."""
    try:
        folder = folder.resolve()
        for each in [folder] + list(folder.parents):
            if (each / ".git").exists():
                return each
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def refusal(command, root, cwd, powershell=False):
    """Why a shell command is refused, or None. `cwd` is the folder where the
    agent would run it."""
    # Cheap: most commands have nothing to do with a branch.
    if not re.search(r"git", command, re.I) or not re.search(r"switch|checkout|branch|worktree", command):
        return None
    return _Reader(Path(root), cwd or os.getcwd()).read(command, powershell)
