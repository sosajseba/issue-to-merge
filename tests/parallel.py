"""Run the test modules in parallel: each one in its own process, as many at
once as the machine has CPUs, and the output of each one whole when it ends.

  python tests/parallel.py [-j N] [--timeout SECONDS]

The CI runs it (#83): on macOS and Windows starting processes and writing
files is slow, and one module after another took up to 20 minutes. It exits
with 1 if a module fails, is cut at its time limit or runs no test. The
environment goes as it is to each module (PYTHONPATH=src, ITM_TEST_TMUX);
they run from the root of the repo, as `python -m unittest tests.<module> -v`.
"""
import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# A module that takes longer is hung: it is cut and fails, with its output.
DEFAULT_TIMEOUT = 900
RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)


def modules():
    """The test modules, the biggest files first: the slow ones start early
    and the small ones fill the gaps at the end."""
    files = sorted(HERE.glob("test*.py"), key=lambda f: (-f.stat().st_size, f.name))
    return [HERE.name + "." + f.stem for f in files]


def run(module, timeout):
    """(module, return code, seconds, output). The output goes to a file, not
    a pipe: a process that the module leaves behind does not keep it open.
    stdin is this one's, as with unittest discover: on Windows the NUL device
    says it is a terminal, and a test without one would find one."""
    start = time.monotonic()
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen([sys.executable, "-m", "unittest", module, "-v"], cwd=str(ROOT),
                                stdout=out, stderr=subprocess.STDOUT)
        try:
            code = proc.wait(timeout=timeout)
            cut = ""
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            code = 1
            cut = "\n%s was cut after %d s.\n" % (module, timeout)
        out.seek(0)
        # print() writes \r\n on Windows: one of the module's would double it.
        text = out.read().decode("utf-8", "replace").replace("\r\n", "\n") + cut
    ran = RAN_RE.search(text)
    if not cut and (not ran or ran.group(1) == "0"):
        code, text = 1, text + "\n%s ran no test.\n" % module
    return module, code, time.monotonic() - start, text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the test modules in parallel.")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1,
                        help="modules at once (default: the CPUs, %(default)s)")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT,
                        help="seconds a module may take (default %(default)s)")
    args = parser.parse_args(argv)
    names = modules()
    start = time.monotonic()
    results = []
    print("%d modules, %d at once" % (len(names), max(args.jobs, 1)), flush=True)
    with concurrent.futures.ThreadPoolExecutor(max(args.jobs, 1)) as pool:
        for future in concurrent.futures.as_completed([pool.submit(run, n, args.timeout) for n in names]):
            module, code, seconds, text = future.result()
            results.append((module, code, seconds))
            print("\n===== %s: %s in %.1f s =====" % (module, "ok" if code == 0 else "FAILED", seconds))
            print(text.rstrip(), flush=True)
    failed = [m for m, code, _ in results if code != 0]
    print("\n===== the slowest modules =====")
    for module, _, seconds in sorted(results, key=lambda r: -r[2])[:10]:
        print("%7.1f s  %s" % (seconds, module))
    print("\n%d modules in %.1f s" % (len(results), time.monotonic() - start))
    if failed:
        print("FAILED: " + ", ".join(sorted(failed)))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
