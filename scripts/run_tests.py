"""Run the test suite with several processes, one test module in each.

    python scripts/run_tests.py            # half of the processors, at most 8
    python scripts/run_tests.py -j 4

The tests mostly wait for git, so this takes less time than ``python -m
unittest discover -s tests`` where several processors are free. Each process
gets a temp folder of its own (see ``tests/__init__.py``). The output of a
module that fails is printed in full; the last lines are those of unittest.
"""

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
SKIPPED = re.compile(r"^(?:OK|FAILED) \(.*?skipped=(\d+)", re.M)


def test_modules(root):
    """The test modules discovery finds, as dotted names: ``test*.py`` in
    ``tests`` and in the packages below it. The largest file is first: it
    is likely the longest, and a long module that starts last keeps
    everything waiting."""
    files = sorted((root / "tests").rglob("test*.py"),
                   key=lambda path: -path.stat().st_size)
    names = [path.relative_to(root).with_suffix("").parts for path in files]
    return [".".join(parts) for parts in names
            if all(Path(root, *parts[:end], "__init__.py").exists()
                   for end in range(1, len(parts)))]


def totals(output):
    """``(tests run, skipped)`` from the summary of unittest, which comes
    last: a failing test can print another one before it. The first is None
    without a summary."""
    found = list(RAN.finditer(output))
    if not found:
        return None, 0
    skipped = SKIPPED.search(output, found[-1].start())
    return int(found[-1].group(1)), int(skipped.group(1)) if skipped else 0


def run_module(root, name):
    """Run one test module; return ``(name, exit code, output, seconds)``.
    ``-u`` keeps what the tests print before the summary of unittest."""
    started = time.time()
    # What Python writes to a pipe with; None is the code page of the system.
    encoding = os.environ.get("PYTHONIOENCODING", "").split(":")[0] or None
    done = subprocess.run(
        [sys.executable, "-u", "-m", "unittest", "-q", name],
        cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding=encoding,
        errors="replace")
    return name, done.returncode, done.stdout, time.time() - started


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-j", "--jobs", type=int, default=max(
        1, min(8, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--slowest", type=int, default=5)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        # A Windows console or pipe may lack a character of a test's output.
        sys.stdout.reconfigure(errors="backslashreplace")
    names = test_modules(args.root)
    if not names:
        print("no test modules in %s" % (args.root / "tests"))
        return 1
    started = time.time()
    failed, times, ran, skipped = [], [], 0, 0
    with ThreadPoolExecutor(max(1, args.jobs)) as pool:
        jobs = [pool.submit(run_module, args.root, name) for name in names]
        for job in as_completed(jobs):
            name, code, output, seconds = job.result()
            times.append((seconds, name))
            count, skips = totals(output)
            ran += count or 0
            skipped += skips
            # A module that ends without the summary of unittest did not run.
            if code or count is None:
                failed.append(name)
                print("== %s: exit code %d\n%s" % (name, code, output),
                      flush=True)
    for seconds, name in sorted(times, reverse=True)[:args.slowest]:
        print("%6.1fs %s" % (seconds, name))
    print("-" * 70)
    print("Ran %d tests in %.3fs\n" % (ran, time.time() - started))
    notes = (["modules=%d: %s" % (len(failed), ", ".join(sorted(failed)))]
             if failed else [])
    notes += ["skipped=%d" % skipped] if skipped else []
    print(("FAILED" if failed else "OK")
          + (" (%s)" % ", ".join(notes) if notes else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
