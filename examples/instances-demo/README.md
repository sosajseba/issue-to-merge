# instances-demo

A minimal repo that meets the instances contract of issue-to-merge
(`docs/instances.md`): each worktree gets its own SQLite database and port,
so several agent sessions can run its tests at the same time without
stepping on each other.

- `dev.py`: the local environment, with `--instance N --prepare|--env|--remove|--seed`.
- `notes.py`: the app, which reads `DEMO_DB`.
- `tests/`: its tests, which need the variables of an instance.

Try it by hand:

```sh
python dev.py --instance 1 --prepare
python dev.py --instance 1 --env
python dev.py --instance 1 --remove
```

To use it with issue-to-merge, copy this folder into a repo of your own,
declare it in `catalog/instances.tsv` of your work folder:

```
instances-demo	dev.py	DEMO_URL	other
```

(`other`: its `--seed` hands the file to sqlite, not to psql.)

and run `itm instance instances-demo@<issue>` in each worktree.
