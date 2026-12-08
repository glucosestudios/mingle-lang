from pathlib import Path
from parser import Parser, DiagnosticError
from diagnostics import DiagnosticCollector, Span

class Program:
    def __init__(self, lib_dir=None, collector: DiagnosticCollector = None):
        base_dir = Path(__file__).resolve().parent
        self.lib = (base_dir / (lib_dir or "lib")).resolve()
        self.collector = collector or DiagnosticCollector()

        self.loaded = set()
        self.globals = {}
        self.operators = {}
        self.user = []

    def load(self, path):
        path = Path(path).resolve()
        if path in self.loaded:
            return
        self.loaded.add(path)
        is_user = path.suffix == ".mgl"
        try:
            source = path.read_text()
        except OSError as error:
            self.collector.error("E0026", file=str(path), error=error.strerror)
            self.collector.raise_if_errors()
            
        try:
            parser = Parser(source, path.name, self.collector)
            statements = parser.program()
        except DiagnosticError:
            self.collector.raise_if_errors()
            
        for statement in statements:
            self.top_level(statement, is_user)

    def top_level(self, statement, is_user):
        where = f"{statement.file}:{statement.start_line}"
        if statement.kind == "decl":
            name = statement.value
            allowed = name == "types.cast" and not is_user or name == "std.entry" and is_user and name not in self.user
            if name in self.globals and not allowed:
                span = Span(file=statement.file, start_line=statement.start_line, start_col=statement.start_col, end_line=statement.end_line, end_col=statement.end_col)
                self.collector.error("E0009", span=span, name=name)
                self.collector.raise_if_errors()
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
                    span = Span(file=statement.file, start_line=statement.start_line, start_col=statement.start_col, end_line=statement.end_line, end_col=statement.end_col)
                    self.collector.error("E0027", span=span)
                    self.collector.raise_if_errors()
                if is_user and (target == ":/core" or target.startswith(":/core/")):
                    span = Span(file=statement.file, start_line=statement.start_line, start_col=statement.start_col, end_line=statement.end_line, end_col=statement.end_col)
                    self.collector.error("E0011", span=span)
                    self.collector.raise_if_errors()
                self.load(self.lib / (target[2:] + ".mgllib"))
                return
            if name == "core.compiler.operator" and not is_user and len(args) == 2:
                self.operators.setdefault(args[0].value, []).append(args[1])
                return
            if name == "core.compiler.type" and not is_user and len(args) == 1 and args[0].kind == "str":
                # Register a new primitive type (no-op for now, types are recognized by name)
                return
        span = Span(file=statement.file, start_line=statement.start_line, start_col=statement.start_col, end_line=statement.end_line, end_col=statement.end_col)
        self.collector.error("E0008", span=span)
        self.collector.raise_if_errors()