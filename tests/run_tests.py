#!/usr/bin/env python3
"""Differential tests: every program must behave identically on MbVM and as a native binary.

usage: python3 tests/run_tests.py [name ...]     (needs g++, cc and llvmlite)
Programs live in tests/programs/*.mgl and examples/*.mgl; an optional NAME.in is fed to stdin.
Compared: stdout, exit code and the runtime error text after its "mbvm:" / "mingle:" prefix.
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MGLC = ROOT / "compiler" / "mglc"


def run(command, stdin):
    done = subprocess.run(command, input=stdin, capture_output=True, timeout=120)
    error = re.sub(rb"^(mbvm|mingle): ", b"", done.stderr.strip())
    return done.stdout, done.returncode, error


def main():
    work = Path(tempfile.mkdtemp())
    subprocess.run(["g++", "-std=c++17", "-O2", "-o", work / "mbvm", ROOT / "mbvm" / "mbvm.cpp"], check=True)
    names = set(sys.argv[1:])
    programs = sorted(list((ROOT / "tests" / "programs").glob("*.mgl")) + list((ROOT / "examples").glob("*.mgl")))
    failures = 0
    for source in programs:
        if names and source.stem not in names:
            continue
        stdin_file = source.with_suffix(".in")
        stdin = stdin_file.read_bytes() if stdin_file.exists() else b""
        bytecode, native = work / f"{source.stem}.mgb", work / source.stem
        built = [subprocess.run([sys.executable, MGLC, source, *args], capture_output=True, text=True)
                 for args in (["-o", bytecode], ["--native", "-o", native])]
        if built[0].returncode or built[1].returncode:
            same = built[0].returncode == built[1].returncode and built[0].stderr == built[1].stderr
            print(f"{'ok  ' if same else 'FAIL'} {source.stem}: rejected by the compiler"
                  f"{'' if same else ' differently'}")
            failures += not same
            continue
        expected, actual = run([work / "mbvm", bytecode], stdin), run([native], stdin)
        if expected == actual:
            print(f"ok   {source.stem}")
        else:
            failures += 1
            print(f"FAIL {source.stem}\n  vm:     {expected}\n  native: {actual}")
    print(f"{failures} failure(s)")
    sys.exit(1 if failures else 0)


main()
