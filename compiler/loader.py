import re
from pathlib import Path

from parser import Parser, DiagnosticError, span_of, aux_span
from diagnostics import Collector, Label, Span, Suggestion, suggest

DECL_RE = re.compile(r"^(?:types\.function|types\.[a-z]+|core\.compiler\.type)\s+([A-Za-z_][\w.]*)\s*=", re.M)


class Program:
    def __init__(self, lib_dir=None, collector: Collector = None):
        base_dir = Path(__file__).resolve().parent
        self.lib = (base_dir / (lib_dir or "lib")).resolve() if not isinstance(lib_dir, Path) else lib_dir.resolve()
        self.collector = collector or Collector()

        self.loaded = set()
        self.globals = {}
        self.operators = {}
        self.user = []
        self._index = None

    # ---------------------------------------------------------------- library index
    def library_names(self):
        """Every importable library, as ':/name' paths."""
        return sorted(":/" + p.relative_to(self.lib).with_suffix("").as_posix()
                      for p in self.lib.rglob("*.mgllib") if not p.relative_to(self.lib).as_posix().startswith("core"))

    def library_index(self):
        """name -> ':/library' for everything the standard library defines (for 'forgot to import' hints)."""
        if self._index is None:
            self._index = {}
            for path in self.lib.rglob("*.mgllib"):
                lib = ":/" + path.relative_to(self.lib).with_suffix("").as_posix()
                if lib.startswith(":/core"):
                    continue
                try:
                    text = path.read_text()
                except OSError:
                    continue
                for name in DECL_RE.findall(text):
                    self._index.setdefault(name, lib)
        return self._index

    # ---------------------------------------------------------------- loading
    def load(self, path, origin: Span = None):
        path = Path(path).resolve()
        if path in self.loaded:
            return
        self.loaded.add(path)
        is_user = path.suffix == ".mgl"
        try:
            source = path.read_text()
        except (OSError, UnicodeDecodeError) as error:
            reason = error.strerror if isinstance(error, OSError) and error.strerror else "it is not valid UTF-8 text"
            self.collector.add("E0001", msg=f"cannot read `{path.name}`: {reason}", span=origin,
                               help="check that the file exists and that you may read it")
            self.collector.raise_if_errors()
            return
        str_path = str(path)
        self.collector.sources[str_path] = source
        parser = Parser(source, str_path, self.collector)
        statements = parser.program()
        for statement in statements:
            self.top_level(statement, is_user)

    def top_level(self, statement, is_user):
        where = span_of(statement)
        if statement.kind == "decl":
            name = statement.value
            allowed = name == "types.cast" and not is_user or name == "std.entry" and is_user and name not in self.user
            if name in self.globals and not allowed:
                previous = self.globals[name][0]
                in_user = name in self.user
                self.collector.add(
                    "E0009", msg=f"`{name}` is already declared",
                    span=aux_span(statement), label="declared again here",
                    labels=[Label(aux_span(previous), "first declared here")],
                    help=("rename one of them" if in_user else
                          "this name is already defined by the standard library; pick a different name"),
                    name=name)
                self.collector.raise_if_errors()
            self.globals.setdefault(name, []).append(statement)
            if is_user:
                self.user.append(name)
            return
        call = statement.items[0] if statement.kind == "expr" else None
        if call and call.kind == "call" and call.items[0].kind == "name":
            name, args = call.items[0].value, call.items[1:]
            if name == "use":
                self.use(statement, call, args, is_user)
                return
            if name == "core.compiler.operator" and not is_user and len(args) == 2:
                self.operators.setdefault(args[0].value, []).append(args[1])
                return
            if name == "core.compiler.type" and not is_user and len(args) == 1 and args[0].kind == "str":
                return
        self.top_level_error(statement, call)

    def use(self, statement, call, args, is_user):
        where = span_of(statement)
        if len(args) != 1 or args[0].kind != "str":
            self.collector.add("E0014", msg="`use` takes one string: the library to load", span=span_of(call),
                               label="expected `use(\":/name\");`",
                               help='for example `use(":/io");`')
            self.collector.raise_if_errors()
        target = args[0].value
        arg_span = span_of(args[0])
        if not target.startswith(":/"):
            fixed = ":/" + target.lstrip("/:").removesuffix(".mgllib")
            self.collector.add("E0014", msg="`use` paths must start with `:/`", span=arg_span,
                               label="library paths look like \":/name\"",
                               help=f'write `use("{fixed}");`',
                               suggestion=Suggestion(arg_span, f'"{fixed}"', "start the path with `:/`"))
            self.collector.raise_if_errors()
        if is_user and (target == ":/core" or target.startswith(":/core/")):
            self.collector.add("E0018", msg=f"programs cannot import `{target}`", span=arg_span,
                               label="private compiler library",
                               notes=["`core` is the compiler's internal layer; use the public libraries "
                                      "such as \":/std\", \":/io\" and \":/types\" instead"])
            self.collector.raise_if_errors()
        library = self.lib / (target[2:] + ".mgllib")
        if not library.is_file():
            names = self.library_names()
            guess = suggest(target, names)
            help_ = f"did you mean `use(\"{guess}\");`?" if guess else \
                "available libraries: " + ", ".join(names)
            self.collector.add("E0014", msg=f"library `{target}` does not exist", span=arg_span,
                               label=f"no file `{target[2:]}.mgllib` in the library folder",
                               help=help_,
                               suggestion=Suggestion(arg_span, f'"{guess}"', f"use `{guess}`") if guess else None)
            self.collector.raise_if_errors()
        self.load(library, arg_span)

    def top_level_error(self, statement, call):
        kind = statement.kind
        if kind == "assign" or kind == "assign_index":
            msg, label = "assignments are not allowed at the top level", "this is a statement, not a declaration"
        elif call is not None and call.kind == "call":
            callee = call.items[0].value if call.items[0].kind == "name" else "a function"
            msg = f"the call to `{callee}` is not allowed at the top level"
            label = "calls must be inside a function"
        else:
            msg, label = "this statement is not allowed at the top level", "not a declaration"
        self.collector.add(
            "E0008", msg=msg, span=span_of(statement), label=label,
            notes=["a .mgl file may only contain `use(...)`, function declarations "
                   "and `types.function std.entry = main;`"],
            help="move it into a function, for example inside `main`")
        self.collector.raise_if_errors()