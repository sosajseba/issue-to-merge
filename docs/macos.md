# Trying issue-to-merge on a Mac

[Leer en castellano](macos.es.md)

A short check, by hand, that the install and the GitHub token work on macOS.
It takes about ten minutes and touches nothing outside a test folder and one
Keychain item, which the last step removes.

## What you need

- macOS with the command line tools: `xcode-select --install` gives you git
  and Python 3 (any Python 3.8 or newer works).
- [pipx](https://pipx.pypa.io/): `brew install pipx && pipx ensurepath`, or
  without Homebrew, `python3 -m pip install --user pipx && python3 -m pipx ensurepath`.
  Open a new terminal afterwards.
- A GitHub token you can use for the test. A fine-grained one, limited to a
  repo of yours, with Metadata and Contents read-only and Pull requests and
  Issues read and write, is enough.

## 1. Install

```sh
pipx install issue-to-merge
itm --version
```

It prints the version (`issue-to-merge 0.1.1` or newer).

## 2. A test work folder

```sh
itm init ~/itm-try
cd ~/itm-try
itm setup
```

`itm setup` asks for your git e-mail and name, your GitHub account, how git
talks to GitHub and the prefix of the credential store, and then asks you to
confirm. For the protocol, answer `ssh` only if your SSH key is already loaded
in the agent (`ssh-add -l` lists it); otherwise answer `https`. Keep the
prefix as it is (`itm`). It only writes inside `~/itm-try`.

## 3. The token in the Keychain

In this same terminal (not from an agent):

```sh
itm credentials set github-pat
```

Paste the token and press Enter. It is not shown while you paste, and it goes
to your login Keychain without passing through the command line.

```sh
itm credentials check     # [OK] github-pat
itm credentials verify    # [OK] GitHub ... HTTP 200
```

With `ssh` as the protocol, `verify` also checks which account GitHub
recognizes your SSH key as: a `[FAILED] GitHub SSH` there is about the key,
not about the Keychain.

To see it where macOS keeps it: open **Keychain Access**, choose the *login*
keychain and search for `itm:github-pat`. It is a password item whose account
is `github-pat`.

## 4. Something that talks to GitHub

With the name of one of your repos that the token can see:

```sh
itm read <repo> --list
```

It lists the files of its main branch, read through the API. If it fails with "There is no
credential store", the Keychain step did not work: please report it.

## 5. Clean up

```sh
itm credentials rm github-pat    # removes the Keychain item
rm -rf ~/itm-try
pipx uninstall issue-to-merge    # if you do not want to keep it
```

## Reporting

If a step fails, open an issue with the step, the command and its message
(never the token), plus `sw_vers -productVersion` and `python3 --version`.
