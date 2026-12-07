#!/usr/bin/env python3
"""Mingle compiler: python3 mglc.py program.mgl [-o out.mgb] [--lib DIR] [-d]"""
import argparse
import sys
from pathlib import Path

from bytecode import disassemble, encode
from compiler import Compiler
from loader import Program
from parser import CompileError


def main():
    cli = argparse.ArgumentParser(description="Compile Mingle to MbVM bytecode")
    cli.add_argument("source", type=Path)
    cli.add_argument("-o", "--output", type=Path)
    cli.add_argument("--lib", type=Path, default=Path(__file__).parent / "lib")
    cli.add_argument("-d", "--disassemble", action="store_true")
    options = cli.parse_args()
    if options.source.suffix != ".mgl":
        sys.exit("error: the source must be a .mgl file")
    try:
        program = Program(options.lib)
        program.load(options.source)
        compiler = Compiler(program)
        entry = compiler.compile()
    except CompileError as error:
        sys.exit(str(error))
    except RecursionError:
        sys.exit("error: the source is nested too deeply")
    output = options.output or options.source.with_suffix(".mgb")
    output.write_bytes(encode(entry, compiler.constants, compiler.functions))
    if options.disassemble:
        print(disassemble(compiler.constants, compiler.functions))


if __name__ == "__main__":
    main()
