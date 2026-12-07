"""Follows use() lines and collects top-level declarations."""
from pathlib import Path

from parser import CompileError, Parser


class Program:
    def __init__(self, lib_dir):
        self.lib = Path(lib_dir)
        self.loaded = set()
        self.globals = {}      # name -> list of declarations (overloads)
        self.operators = {}    # symbol -> list of intrinsic/macro/function nodes
        self.user = []         # names declared by the .mgl file

    def load(self, path):
        path = Path(path).resolve()
        if path in self.loaded:      # also makes circular imports harmless
            return
        self.loaded.add(path)
        is_user = path.suffix == ".mgl"
        try:
            source = path.read_text()
        except OSError as error:
            raise CompileError(f"cannot read {path}: {error.strerror}")
        for statement in Parser(source, path.name).program():
            self.top_level(statement, is_user)

    def top_level(self, statement, is_user):
        where = f"{statement.file}:{statement.line}"
        if statement.kind == "decl":
            name = statement.value
            allowed = name == "types.cast" and not is_user or name == "std.entry" and is_user and name not in self.user
            if name in self.globals and not allowed:
                raise CompileError(f"{where}: '{name}' is already declared")
            self.globals.setdefault(name, []).append(statement)
            if is_user:
                self.user.append(name)
            return
        call = statement.items[0] if statement.kind == "expr" else None
        if call and call.kind == "call" and call.items[0].kind == "name":
            name, args = call.items[0].value, call.items[1:]
            if name == "use" and len(args) == 1 and args[0].kind == "str":
                target = args[0].value
                if not target.startswith(":/"):
                    raise CompileError(f"{where}: use() paths must start with ':/'")
                if is_user and (target == ":/core" or target.startswith(":/core/")):
                    raise CompileError(f"{where}: .mgl files cannot use {target}")
                self.load(self.lib / (target[2:] + ".mgllib"))
                return
            if name == "core.compiler.operator" and not is_user and len(args) == 2:
                self.operators.setdefault(args[0].value, []).append(args[1])
                return
        raise CompileError(f"{where}: only use() and declarations are allowed at top level")
