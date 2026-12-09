from parser import Node, DiagnosticError, span_of, aux_span
from typesystem import ERROR, has_generic, parse_type, show, signature, subst, unify
from diagnostics import Collector, Label, Span, Suggestion, suggest


class Function:
    def __init__(self, name, args=0, captures=0):
        self.name, self.args, self.captures = name, args, captures
        self.slots = args + captures
        self.code = []
        self.lines = []                 # source position (file, line, col) of every instruction
        self.cur = None
        self.void_calls = set()

    def emit(self, op, arg=0):
        self.code.append([op, arg])
        self.lines.append(self.cur)
        return len(self.code) - 1


class Block:
    def __init__(self, want, inline, origin=None, macro=None):
        self.want, self.inline = want, inline
        self.exits = []
        self.origin = origin            # node that explains where `want` came from
        self.macro = macro              # name of the macro this inline block is an argument of
        self.first_exit = None


class Scope(dict):
    """name -> (slot, type, is_cell), plus bookkeeping for diagnostics."""
    def __init__(self):
        super().__init__()
        self.origin = {}                # name -> declaring node
        self.used = set()


class Context:
    def __init__(self, function, mutable, user):
        self.function, self.mutable, self.user = function, mutable, user
        self.scopes = [Scope()]
        self.blocks = []

    def lookup(self, name, use=True):
        for scope in reversed(self.scopes):
            if name in scope:
                if use:
                    scope.used.add(name)
                return scope[name]

    def origin_of(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope.origin.get(name)

    def declare(self, name, type_, cell, node=None):
        slot = self.function.slots
        self.function.slots += 1
        self.scopes[-1][name] = (slot, type_, cell)
        if node is not None:
            self.scopes[-1].origin[name] = node
        return slot

    def local_names(self):
        names = []
        for scope in self.scopes:
            names.extend(scope)
        return names


def walk(node):
    yield node
    for child in node.items:
        yield from walk(child)


def callee(node):
    if node.kind == "call" and node.items[0].kind == "name":
        return node.items[0].value


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


class Compiler:
    def __init__(self, program, collector: Collector):
        self.program = program
        self.collector = collector
        self.constants, self.functions = [], []
        self.indexes, self.queue = {}, []

    # ------------------------------------------------------------------ errors
    def error(self, where, code, msg, label="", labels=None, notes=None, help=None, suggestion=None):
        span = where if isinstance(where, Span) else span_of(where)
        self.collector.add(code, msg=msg, span=span, label=label, labels=labels, notes=notes, help=help,
                           suggestion=suggestion)
        raise DiagnosticError(self.collector.diags)

    def src(self, node):
        return self.collector.text_of(span_of(node))

    def sig_text(self, name, params, output):
        def one(n, t):
            kind = f"types.{show(t[1])}" if isinstance(t, tuple) and t[0] == "typeof" else show(t)
            return f"{kind} {n}"
        return f"{name}({', '.join(one(n, t) for n, t in params)}) -> {show(output)}"

    def declared_signature(self, name):
        """`name(types.int a) -> int` for a user/library std.function, or None."""
        decls = self.program.globals.get(name)
        if not decls:
            return None, None
        value = decls[0].items[1]
        if callee(value) != "std.function" or len(value.items) != 4:
            return None, decls[0]
        try:
            params, output = signature(value.items[1], value.items[2], Collector())
        except DiagnosticError:
            return None, decls[0]
        return (params, output), decls[0]

    def conversion_help(self, node, want, got):
        """(help text, Suggestion) that turns `got` into `want`, when that is a sensible conversion."""
        src = self.src(node) or "value"
        simple = node.kind in ("name", "call", "int", "float", "str", "index")
        wrapped = src if simple else f"({src})"
        span = span_of(node)

        def conv(target, why):
            rep = f"types.cast({src}, types.{target})"
            return why, Suggestion(span, rep, f"convert the value to `{target}`")
        if got == "void":
            return "a call that returns `void` has no value; it can only be used as a statement", None
        if want == "string" and got in ("int", "bool", "float"):
            return conv("string", f"convert the {got} to text with `types.cast`")
        if want == "int" and got == "string":
            h, s = conv("int", "convert the text to a number with `types.cast`; it stops the program if the text "
                               "is not a number, so use `types.tryCast(text, types.int)` for untrusted input")
            return h, s
        if want == "int" and got == "float":
            return conv("int", "convert with `types.cast` (this drops the decimals)")
        if want == "float" and got == "int":
            return conv("float", "convert with `types.cast`; Mingle never converts numbers implicitly")
        if want == "float" and got == "string":
            return conv("float", "convert the text to a float with `types.cast`")
        if want == "bool" and got == "int":
            rep = f"{wrapped} != 0"
            return ("Mingle has no truthiness; compare explicitly", Suggestion(span, rep, "compare with zero"))
        if want == "int" and got == "bool":
            return "booleans are not numbers; use `std.if(flag, { return(1); }, { return(0); })`", None
        if want == "bool" and got == "string":
            return "compare the text instead, for example `text == \"yes\"`", None
        if want == "void":
            return "this function returns nothing; to return a value, change its declared output type", None
        return None, None

    # ------------------------------------------------------------------ program
    def compile(self):
        entries = [d for d in self.program.globals.get("std.entry", []) if d.file.endswith(".mgl")]
        if not entries:
            self.no_entry()

        for name in self.program.user:
            if name == "std.entry":
                continue
            node = self.program.globals[name][0]
            try:
                if callee(node.items[1]) != "std.function":
                    kind = self.src(node.items[0]) or "value"
                    self.error(node, "E0008", f"`{name}` is not a function: only functions can be declared at the top level",
                               label=f"top-level `{kind}` declaration",
                               notes=["a .mgl file may only contain `use(...)`, function declarations "
                                      "and `types.function std.entry = main;`"],
                               help=f"declare `{name}` inside a function, or pass it around as an input; "
                                    f"functions are written `types.function {name} = std.function((inputs), output, {{ body }});`")
                self.global_function(name)
            except DiagnosticError:
                pass

        decl = entries[-1]
        rhs = decl.items[1]
        index = type_ = None
        try:
            if rhs.kind == "name":
                index, type_ = self.global_function(rhs.value, rhs)
            elif callee(rhs) == "std.function":
                params, output, body = self.function_parts(rhs)
                index, type_ = self.new_function("<entry>", params, output, body, [], True)
            else:
                self.error(rhs, "E0008", "`std.entry` must be set to a function",
                           label="expected a function name or std.function(...)",
                           help="write `types.function std.entry = main;` where `main` is declared with std.function")
            if type_[1]:
                self.error(rhs, "E0008", "the entry function cannot take inputs",
                           label=f"this function takes {plural(len(type_[1]), 'input')}",
                           labels=[Label(aux_span(decl), "used as the entry point here")],
                           help="the entry function is called with no inputs: `std.function((), types.void, { ... })`; "
                                "use os.arg(i) to read command-line arguments")
        except DiagnosticError:
            pass

        while self.queue:
            build = self.queue.pop(0)
            try:
                build()
            except DiagnosticError:
                pass                                    # keep going: report errors in other functions too
        self.collector.raise_if_errors()
        for function in self.functions:
            self.tail_calls(function)
        return index

    def no_entry(self):
        user_files = sorted({d.file for ds in self.program.globals.values() for d in ds if d.file.endswith(".mgl")})
        funcs = [n for n in self.program.user if n != "std.entry"]
        pick = "main" if "main" in funcs else (funcs[-1] if funcs else "main")
        span = None
        if user_files:
            file = user_files[0]
            text = self.collector.sources.get(file, "")
            lines = text.rstrip("\n").split("\n")
            last = len(lines)
            span = Span(file, last, 1, last, max(len(lines[-1]), 1) + 1)
        self.collector.add("E0010", msg="this program has no entry point", span=span,
                           label="the file ends without `std.entry`",
                           notes=["the compiler needs to know which function to run first"],
                           help=f"add this line at the end of the file:\n    types.function std.entry = {pick};")
        raise DiagnosticError(self.collector.diags)

    def global_function(self, name, at=None):
        decls = self.program.globals.get(name)
        if not decls or callee(decls[0].items[1]) != "std.function":
            where = at or (decls[0] if decls else None)
            if not decls:
                candidates = [n for n in self.program.user if n != "std.entry"]
                guess = suggest(name, candidates)
                self.error(where, "E0002", f"cannot find a function named `{name}`",
                           label="no function with this name",
                           help=(f"did you mean `{guess}`?" if guess else
                                 "declare it first: `types.function " + name + " = std.function((), types.void, { ... });`"),
                           suggestion=Suggestion(span_of(where), guess, f"use `{guess}`") if guess and at else None)
            self.error(where, "E0002", f"`{name}` is not a function declared with std.function",
                       label="this must be a function",
                       labels=[Label(aux_span(decls[0]), f"`{name}` is declared here")],
                       help="only `types.function name = std.function(...)` declarations can be used here")
        if name not in self.indexes:
            value = decls[0].items[1]
            params, output, body = self.function_parts(value)
            self.indexes[name] = self.new_function(name, params, output, body, [], value.file.endswith(".mgl"))
        return self.indexes[name]

    def function_parts(self, value):
        n = len(value.items) - 1
        if n != 3:
            self.error(value, "E0003", f"`std.function` takes 3 inputs but {n} {'was' if n == 1 else 'were'} given",
                       label="expected `std.function((inputs), output, { body })`",
                       help="the three inputs are: the parameters in parentheses, the output type, and the body in braces")
        if value.items[3].kind != "block":
            body = value.items[3]
            self.error(body, "E0003", "the body of a function must be a block `{ ... }`",
                       label="expected `{`",
                       help="wrap the body in braces: `std.function((), types.void, { ...statements... })`")
        params, output = signature(value.items[1], value.items[2], self.collector)
        body = value.items[3]
        body.output_node = value.items[2]
        return params, output, body

    def new_function(self, name, params, output, body, captures, user):
        index = len(self.functions)
        function = Function(name, len(params), len(captures))
        function.cur = (body.file, body.line, body.col)
        self.functions.append(function)
        mutable = {n.value for n in walk(body) if n.kind == "assign"}
        context = Context(function, mutable, user)
        for slot, (param, type_) in enumerate(params):
            context.scopes[0][param] = (slot, type_, False)
        for offset, (captured, type_, cell) in enumerate(captures):
            context.scopes[0].setdefault(captured, (len(params) + offset, type_, cell))
        out_node = getattr(body, "output_node", None)
        block = Block(output, inline=False, origin=out_node)

        def build():
            for slot, (param, type_) in enumerate(params):
                if param in mutable:
                    cell = context.declare(param, type_, True)
                    function.emit("NEW_CELL", cell)
                    function.emit("LOAD", slot)
                    function.emit("LOAD", cell)
                    function.emit("CELL_SET")
            context.blocks.append(block)
            if self.statements(context, body.items):
                if unify(block.want, "void", {}) is None:
                    self.missing_return(name, body, block, out_node)
                block.want = block.want or "void"
                function.cur = (body.file, body.end_line, max(body.end_col - 1, 1))
                function.emit("PUSH_VOID")
                function.emit("RET")

        if output is None:
            build()
        else:
            self.queue.append(build)
        return index, ("fn", tuple(t for _, t in params), block.want or "never")

    def missing_return(self, name, body, block, out_node):
        end = Span(body.file, body.end_line, max(body.end_col - 1, 1), body.end_line, body.end_col)
        who = {"<block>": "this block", "<entry>": "the entry function"}.get(name, f"function `{name}`")
        labels = []
        if out_node is not None:
            labels.append(Label(span_of(out_node), f"declared to return `{show(block.want)}` here"))
        has_if_return = any(callee(n) == "std.if" and any(callee(m) == "return" for m in walk(n)) for n in walk(body))
        notes = []
        help_ = f"add `return(value);` at the end, with a `{show(block.want)}` value"
        if has_if_return:
            notes.append("`return(x)` only leaves the nearest braces, so a `return` inside a `std.if` branch "
                         "does not return from the function")
            help_ = "return the value of the whole `std.if`: `return(std.if(cond, { return(a); }, { return(b); }));`"
        self.error(end, "E0015", f"{who} must return a `{show(block.want)}` on every path, but can reach its end without one",
                   label="the function ends here without returning", labels=labels, notes=notes, help=help_)

    # ------------------------------------------------------------------ statements
    def statements(self, context, statements):
        scope = Scope()
        context.scopes.append(scope)
        reachable = True
        for i, statement in enumerate(statements):
            depth = len(context.blocks), len(context.scopes)
            try:
                reachable = self.statement(context, statement)
            except DiagnosticError:
                del context.blocks[depth[0]:], context.scopes[depth[1]:]
                if statement.kind == "decl" and statement.value not in scope:
                    context.declare(statement.value, ERROR, False)       # stop follow-on "unknown name" errors
                    scope.used.add(statement.value)
            if not reachable:
                rest = statements[i + 1:]
                if rest and context.user:
                    self.collector.warn("W0002", msg="unreachable code", span=span_of(rest[0]),
                                        label="this code can never run",
                                        labels=[Label(span_of(statement), "everything after this is skipped")],
                                        help="remove the unreachable statements, or move them before the `return`")
                break
        context.scopes.pop()
        if context.user:
            for name, node in scope.origin.items():
                if name not in scope.used and not name.startswith("_") and name in scope:
                    self.collector.warn("W0001", msg=f"unused variable `{name}`", span=aux_span(node),
                                        label="this variable is never read",
                                        help=f"use it, remove it, or rename it to `_{name}` to silence this warning",
                                        suggestion=Suggestion(aux_span(node), f"_{name}", "mark it as unused")
                                        if node.kind == "decl" else None)
        return reachable

    def statement(self, context, node):
        f = context.function
        f.cur = (node.file, node.line, node.col)
        if node.kind == "decl":
            self.declaration(context, node)
        elif node.kind == "assign":
            name = node.value
            local = context.lookup(name, use=False)
            if not local:
                self.unknown_assign(context, node)
            origin = context.origin_of(name)
            why = None
            if origin is not None and origin.kind == "decl":
                why = (origin.items[0], f"`{name}` was declared as `{show(local[1])}` here")
            self.expect(context, node.items[0], local[1], why)
            f.cur = (node.file, node.line, node.col)
            f.emit("LOAD", local[0])
            f.emit("CELL_SET")
        elif node.kind == "assign_index":
            index_node, value_node = node.items
            obj_type = self.expression(context, index_node.items[0])
            if obj_type == ERROR:
                return True
            if obj_type == "array":
                elem = "int"
            elif isinstance(obj_type, tuple) and obj_type[0] == "array":
                elem = obj_type[1]
            elif isinstance(obj_type, tuple) and obj_type[0] == "tuple":
                self.error(index_node, "E0006", "tuples cannot be modified",
                           label="this is a tuple, and tuples are immutable",
                           help="build a new tuple instead: `t = types.tuple(newValue, t[1]);`")
            elif obj_type == "string":
                self.error(index_node, "E0006", "strings cannot be modified",
                           label="this is a string, and strings are immutable",
                           help="build a new string with types.slice and `+`")
            else:
                self.error(index_node.items[0], "E0006", f"cannot assign to an element of a `{show(obj_type)}`",
                           label="only arrays support element assignment")
            self.expect(context, index_node.items[1], "int", (index_node.items[1], "array indexes are `int`")
                        if False else None)
            self.expect(context, value_node, elem)
            f.cur = (node.file, node.line, node.col)
            f.emit("ARR_SET")
        else:
            expr = node.items[0]
            type_ = self.expression(context, expr, statement=True)
            if type_ == "never":
                return False
            if type_ == ERROR:
                f.emit("POP")
                return True
            if type_ != "void":
                self.unused_value(expr, type_)
            f.emit("POP")
        return True

    def unused_value(self, expr, type_):
        help_ = "store it in a variable (`types.int result = ...;`), return it, or remove the statement"
        notes = []
        if callee(expr) == "std.if":
            help_ = "use the value: `return(std.if(...));` or `types.int x = std.if(...);`"
            notes.append("both branches of `std.if` give a value here, so the whole `std.if` is a value that is being ignored")
        elif expr.kind == "binary" and expr.value == "==" and expr.items[0].kind == "name":
            lhs = self.src(expr.items[0])
            rhs = self.src(expr.items[1])
            self.error(expr, "E0007", f"the comparison result (`{show(type_)}`) is ignored",
                       label="this compares, it does not assign",
                       help=f"`==` compares two values. To assign, write `{lhs} = {rhs};`",
                       suggestion=Suggestion(aux_span(expr), "=", "use `=` to assign"))
        self.error(expr, "E0007", f"a value of type `{show(type_)}` is ignored",
                   label=f"this gives a `{show(type_)}` that is never used", notes=notes, help=help_)

    def unknown_assign(self, context, node):
        name = node.value
        target = aux_span(node)
        if name in self.program.globals:
            kind = "a function" if callee(self.program.globals[name][0].items[1]) == "std.function" else "a library name"
            self.error(target, "E0006", f"cannot assign to `{name}` because it is {kind}, not a variable",
                       label="not a local variable",
                       help="only local variables can be assigned; declare one first: `types.int value = 0;`")
        guess = suggest(name, context.local_names())
        self.error(target, "E0002", f"cannot assign to `{name}`: no variable with this name is in scope",
                   label="not declared in this scope",
                   help=(f"did you mean `{guess}`?" if guess else
                         f"declare it first with its type, for example `types.int {name} = 0;`"),
                   suggestion=Suggestion(target, guess, f"use `{guess}`") if guess else None)

    def declaration(self, context, node):
        f, name = context.function, node.value
        type_node, value = node.items
        name_span = aux_span(node)
        if name in context.scopes[-1]:
            previous = context.scopes[-1].origin.get(name)
            labels = [Label(aux_span(previous), "first declared here")] if previous is not None else []
            self.error(name_span, "E0009", f"`{name}` is already declared in this block",
                       label="declared again here", labels=labels,
                       help=f"to change its value, assign without the type: `{name} = ...;`")
        is_function = type_node.kind == "name" and type_node.value == "types.function"
        declared = None if is_function else parse_type(type_node, self.collector)
        recursive = any(n.kind == "name" and n.value == name for n in walk(value))
        cell = name in context.mutable or recursive
        why = (type_node, f"`{name}` is declared as `{show(declared)}` here") if declared is not None else None
        if cell:
            if is_function and callee(value) == "std.function":
                params, output, _ = self.function_parts(value)
                declared = ("fn", tuple(t for _, t in params), output)
            if declared is None:
                self.error(type_node, "E0003", f"`{name}` needs its full function type",
                           label="plain `types.function` is not enough here",
                           notes=["a function that calls itself, or that is assigned after it is declared, "
                                  "cannot have its type inferred"],
                           help=f"write `types.function((inputs), output) {name}`, e.g. "
                                f"`types.function((types.int n), types.int) {name} = ...;`")
            slot = context.declare(name, declared, True, node)
            f.cur = (node.file, node.line, node.col)
            f.emit("NEW_CELL", slot)
            self.expect(context, value, declared, why)
            f.emit("LOAD", slot)
            f.emit("CELL_SET")
        else:
            actual = self.expect(context, value, declared, why)
            if actual == ERROR:
                actual = declared if declared is not None else ERROR
            if is_function and (isinstance(actual, str) or actual[0] != "fn"):
                self.error(value, "E0004", f"expected a function, found `{show(actual)}`",
                           label="`types.function` variables must hold a function",
                           labels=[Label(span_of(type_node), "declared as a function here")])
            f.emit("STORE", context.declare(name, actual, False, node))

    def mismatch(self, node, want, got, why=None):
        help_, suggestion = self.conversion_help(node, want, got)
        labels = [Label(span_of(why[0]), why[1])] if why else []
        self.error(node, "E0004", f"mismatched types: expected `{show(want)}`, found `{show(got)}`",
                   label=f"expected `{show(want)}`, found `{show(got)}`", labels=labels,
                   help=help_, suggestion=suggestion)

    def expect(self, context, node, want, why=None):
        got = self.expression(context, node, want)
        if got == ERROR:
            return want if want is not None else ERROR
        result = unify(want, got, {})
        if result is None:
            self.mismatch(node, want, got, why)
        if got == "never":
            self.error(node, "E0004", "this expression never produces a value",
                       label="it leaves the block, so there is no value here",
                       help="`return(...)` and `std.quit()` must be statements of their own")
        return result

    def constant(self, context, value):
        key = (type(value), repr(value))
        for i, existing in enumerate(self.constants):
            if (type(existing), repr(existing)) == key:
                break
        else:
            i = len(self.constants)
            self.constants.append(value)
        context.function.emit("PUSH_CONST", i)
        return "string" if isinstance(value, str) else "float" if isinstance(value, float) else "int"

    def expression(self, context, node, want=None, statement=False):
        f = context.function
        f.cur = (node.file, node.line, node.col)
        if node.kind == "int":
            if node.value >= 2 ** 63:
                self.error(node, "E0013", f"the number {node.value} is too large for an `int`",
                           label="does not fit in 64 bits",
                           notes=["`types.int` holds -9223372036854775808 to 9223372036854775807"],
                           help="use a smaller number, or split the value into two parts")
            return self.constant(context, node.value)
        if node.kind in ("str", "float"):
            return self.constant(context, node.value)
        if node.kind == "name":
            return self.name(context, node)
        if node.kind == "block":
            fn = want if isinstance(want, tuple) and want[0] == "fn" else ("fn", (), None)
            if fn[1]:
                self.error(node, "E0001", "a bare block cannot take inputs",
                           label=f"a function with {plural(len(fn[1]), 'input')} is expected here",
                           help="write `std.function((types.int a), types.int, { ... })` instead of `{ ... }`")
            return self.closure(context, [], fn[2], node)
        if node.kind == "index":
            return self.index(context, node)
        if node.kind == "unary" and node.value == "-" and node.items[0].kind in ("int", "float"):
            operand = node.items[0]
            if operand.kind == "int" and operand.value > 2 ** 63:
                self.error(node, "E0013", f"the number -{operand.value} is too small for an `int`",
                           label="does not fit in 64 bits",
                           notes=["`types.int` holds -9223372036854775808 to 9223372036854775807"])
            return self.constant(context, -operand.value)
        if node.kind in ("binary", "unary"):
            return self.operator(context, node, want, statement)
        if node.kind == "call":
            return self.call(context, node, want, statement)
        if node.kind == "group":
            self.error(node, "E0001", "a parenthesised list is not a value",
                       label="a list of values in parentheses",
                       help="to group values into one, write `types.tuple(a, b)`; "
                            "parentheses with several items are only used for function inputs")
        if node.kind == "param":
            self.error(node, "E0001", "`type name` is only allowed in function inputs",
                       label="a parameter declaration, not a value",
                       help="parameters are declared inside `std.function((types.int name), ...)`")
        self.error(node, "E0001", "this is not a value", label="expected a value")

    def index(self, context, node):
        f = context.function
        obj_type = self.expression(context, node.items[0])
        index = node.items[1]
        if obj_type == ERROR:
            return ERROR
        if isinstance(obj_type, str):
            if obj_type != "array":
                help_ = "use `types.charAt(s, i)` to read one character of a string" if obj_type == "string" else \
                    "only tuples (`t[0]`) and arrays (`a[i]`) can be indexed"
                self.error(node, "E0016", f"cannot index a value of type `{show(obj_type)}`",
                           label=f"this is a `{show(obj_type)}`, not a tuple or array",
                           labels=[Label(span_of(index), "this index")], help=help_)
            self.expect(context, index, "int")
            f.cur = (node.file, node.line, node.col)
            f.emit("ARR_GET")
            return "int"
        if obj_type[0] == "tuple":
            count = len(obj_type[1])
            if index.kind != "int":
                self.error(index, "E0016", "a tuple index must be a constant number",
                           label="this is not a constant",
                           notes=[f"the tuple has {plural(count, 'element')}, indexed 0 to {count - 1}"],
                           help="tuples are fixed-size: write the index as a literal, like `t[0]`. "
                                "For a variable index use an array")
            if index.value >= count:
                self.error(index, "E0016", f"tuple index {index.value} is out of range",
                           label=f"valid indexes are 0 to {count - 1}" if count else "this tuple is empty",
                           labels=[Label(span_of(node.items[0]), f"a tuple of {plural(count, 'element')}: "
                                                                  f"`{show(obj_type)}`")],
                           help="tuple indexes start at 0")
            f.emit("GET", index.value)
            return obj_type[1][index.value]
        if obj_type[0] == "array":
            self.expect(context, index, "int")
            f.cur = (node.file, node.line, node.col)
            f.emit("ARR_GET")
            return obj_type[1]
        self.error(node, "E0016", f"cannot index a value of type `{show(obj_type)}`",
                   label="only tuples and arrays can be indexed")

    def operator(self, context, node, want, statement):
        op = node.value
        options = []
        for o in self.program.operators.get(op, []):
            if len(signature(o.items[1], o.items[2], self.collector)[0]) == len(node.items):
                options.append(o)
        if not options:
            self.unknown_operator(node)
        return self.apply(context, node, op, options, node.items, statement, want)

    def unknown_operator(self, node):
        op = node.value
        if op == "!":
            operand = node.items[0]
            text = self.src(operand) or "x"
            wrapped = text if operand.kind in ("name", "call", "index", "int", "str") else f"({text})"
            self.error(node, "E0001", "Mingle has no `!` operator",
                       label="`!` is not an operator here",
                       help=f"compare with false instead: `{wrapped} == false`",
                       suggestion=Suggestion(span_of(node), f"{wrapped} == false", "negate by comparing with `false`"))
        self.error(aux_span(node), "E0001", f"unknown operator `{op}`", label="not an operator Mingle supports")

    def name(self, context, node):
        f, name = context.function, node.value
        local = context.lookup(name)
        if local:
            f.emit("LOAD", local[0])
            if local[2]:
                f.emit("CELL_GET")
            return local[1]
        if context.user and name.startswith("core."):
            self.error(node, "E0018", f"`{name}` is private to the compiler", label="`core.*` is not accessible here")
        decls = self.program.globals.get(name)
        if not decls:
            self.unknown_name(context, node)
        value = decls[0].items[1]
        if callee(value) == "std.function":
            index, type_ = self.global_function(name, node)
            f.emit("PUSH_FUNC", index)
            return type_
        if callee(value) == "core.compiler.intrinsic" and len(value.items) == 4 \
                and decls[0].items[0].value != "types.function":
            return self.expand(context, node, value, ())
        self.error(node, "E0002", f"`{name}` cannot be used as a value",
                   label="this is a built-in operation, not a value",
                   help=f"built-in operations must be called directly: `{name}(...)`. "
                        "To pass one around, wrap it: `std.function((types.int x), types.int, { return(...); })`")

    def unknown_name(self, context, node):
        name = node.value
        index = self.program.library_index()
        visible = [n for n in self.program.globals if not n.startswith("core.")]
        candidates = context.local_names() + visible
        guess = suggest(name, candidates)
        lib = index.get(name)
        local_guess = suggest(name, context.local_names())
        if lib and lib not in {":/" + str(p.relative_to(self.program.lib).with_suffix("").as_posix())
                               for p in self.program.loaded if self.program.lib in p.parents}:
            self.error(node, "E0002", f"cannot find `{name}` in this scope",
                       label="not found",
                       notes=[f"`{name}` is defined in the library `{lib}`, which this file has not imported"],
                       help=f"add `use(\"{lib}\");` at the top of the file")
        help_ = None
        sugg = None
        if guess:
            what = "variable" if guess in context.local_names() else "name"
            help_ = f"a similar {what} exists: `{guess}`"
            sugg = Suggestion(span_of(node), guess, f"use `{guess}`")
        elif local_guess:
            help_ = f"did you mean `{local_guess}`?"
        else:
            help_ = ("variables must be declared with a type before they are used, "
                     f"e.g. `types.int {name} = 0;`; names are case-sensitive")
        notes = []
        if "." in name and name.rsplit(".", 1)[0] not in {n.rsplit(".", 1)[0] for n in visible if "." in n}:
            notes.append(f"no library provides names starting with `{name.rsplit('.', 1)[0]}.`")
        self.error(node, "E0002", f"cannot find `{name}` in this scope", label="not found in this scope",
                   notes=notes, help=help_, suggestion=sugg)

    def closure(self, context, params, output, body):
        f, own = context.function, {p for p, _ in params}
        captures = []
        for n in walk(body):
            used = n.value if n.kind in ("name", "assign") else None
            if used and used not in own and context.lookup(used) and used not in [c[0] for c in captures]:
                captures.append((used, *context.lookup(used)[1:]))
        index, type_ = self.new_function("<block>", params, output, body, captures, context.user)
        for name, _, _ in captures:
            f.emit("LOAD", context.lookup(name)[0])
        f.emit("CLOSURE" if captures else "PUSH_FUNC", index)
        return type_

    def call(self, context, node, want, statement):
        f, name, args = context.function, callee(node), node.items[1:]
        if name == "std.function":
            return self.closure(context, *self.function_parts(node))
        if name == "types.tuple":
            wanted = want[1] if isinstance(want, tuple) and want[0] == "tuple" else [None] * len(args)
            if len(wanted) != len(args):
                self.error(aux_span(node), "E0005", f"expected a tuple of {plural(len(wanted), 'value')}, "
                           f"but {len(args)} {'was' if len(args) == 1 else 'were'} given",
                           label=f"{plural(len(args), 'value')} here",
                           notes=[f"the expected type is `{show(want)}`"])
            parts = tuple(self.expect(context, a, w) for a, w in zip(args, wanted))
            f.cur = (node.file, node.line, node.col)
            f.emit("MAKE_TUPLE", len(args))
            return ("tuple", parts)
        if name and not context.lookup(name, use=False):
            if context.user and name.startswith("core."):
                self.error(node.items[0], "E0018", f"`{name}` is private to the compiler",
                           label="`core.*` is not accessible here")
            decls = self.program.globals.get(name, [])
            options = [d.items[1] for d in decls
                       if callee(d.items[1]) in ("core.compiler.intrinsic", "core.compiler.macro")]
            if options:
                return self.apply(context, node, name, options, args, statement, want)
        type_ = self.expression(context, node.items[0])
        return self.finish_call(context, node, type_, args, name)

    def finish_call(self, context, node, type_, args, name=None):
        if type_ == ERROR:
            for arg in args:
                self.expression(context, arg)
            return ERROR
        shown = name or (self.src(node.items[0]) if node.items else "function")
        if isinstance(type_, str) or type_[0] != "fn":
            self.error(node.items[0] if node.kind == "call" else node, "E0005",
                       f"cannot call `{shown}`: it is a `{show(type_)}`, not a function",
                       label=f"this is a `{show(type_)}`",
                       help="only functions can be called with `(...)`")
        declared, decl = self.declared_signature(name) if name else (None, None)
        labels = [Label(aux_span(decl), f"`{name}` is declared here")] if decl is not None and name else []
        sig = self.sig_text(name, *declared) if declared else f"{shown}: {show(type_)}"
        if len(args) != len(type_[1]):
            need, got = len(type_[1]), len(args)
            call_span = node.aux if node.aux is not None else span_of(node)
            if got > need:
                extra = args[need]
                self.error(extra, "E0005", f"`{shown}` takes {plural(need, 'input')} but {got} "
                           f"{'was' if got == 1 else 'were'} given",
                           label=f"unexpected extra input" if got - need == 1 else "unexpected extra inputs",
                           labels=labels, notes=[f"signature: {sig}"],
                           help=f"remove the extra input{'s' if got - need > 1 else ''}")
            self.error(call_span, "E0005", f"`{shown}` takes {plural(need, 'input')} but {got} "
                       f"{'was' if got == 1 else 'were'} given",
                       label=f"expected {plural(need, 'input')}, found {got}", labels=labels,
                       notes=[f"signature: {sig}"],
                       help=f"add the missing input{'s' if need - got > 1 else ''}")
        for i, (arg, param) in enumerate(zip(args, type_[1])):
            why = None
            if declared:
                pname = declared[0][i][0]
                pnodes = self.program.globals[name][0].items[1].items[1]
                pitems = pnodes.items if pnodes.kind == "group" else (pnodes,)
                if i < len(pitems) and pitems[i].kind == "param":
                    why = (pitems[i], f"parameter `{pname}` is declared as `{show(param)}` here")
            self.expect(context, arg, param, why)
        context.function.cur = (node.file, node.line, node.col)
        index = context.function.emit("CALL", len(args))
        if type_[2] == "void":
            context.function.void_calls.add(index)
        return type_[2]

    def probe_types(self, context, args):
        """Type the arguments without keeping the code (used to choose between overloads of different kinds)."""
        saved = context.function
        scratch = Function("<probe>", saved.args, saved.captures)
        scratch.slots = saved.slots
        scratch.cur = saved.cur
        context.function = scratch
        try:
            return [self.expression(context, a) for a in args]
        finally:
            context.function = saved

    def apply(self, context, node, name, options, args, statement, want=None):
        f = context.function
        is_operator = node.kind in ("binary", "unary")
        if len({callee(o) for o in options}) > 1:           # e.g. unary minus for int (a function) and float (an intrinsic)
            probed = self.probe_types(context, args)
            for option in options:
                params = signature(option.items[1], option.items[2], self.collector)[0]
                if all(p[1][0] == "typeof" or unify(p[1], t, {}) is not None for p, t in zip(params, probed)):
                    options = [option]
                    break
            else:
                options = [options[0]]
        kind = callee(options[0])
        if kind == "std.function":
            params, output, body = self.function_parts(options[0])
            index, type_ = self.new_function(name, params, output, body, [], False)
            f.cur = (node.file, node.line, node.col)
            f.emit("PUSH_FUNC", index)
            return self.finish_call(context, node, type_, args, None if is_operator else name)
        signatures = [signature(o.items[1], o.items[2], self.collector) for o in options]
        if any(len(s[0]) != len(args) for s in signatures):
            self.wrong_arity(node, name, signatures, args, is_operator)
        if kind == "core.compiler.macro":
            if name in ("return", "std.quit") and not statement:
                self.error(node, "E0001", f"`{name}()` must be a statement of its own",
                           label="it cannot be used inside an expression",
                           help=f"put `{name}(...)` on its own line, ending with `;`. To return the value of an `std.if`, "
                                "write `return(std.if(...));`")
            return self.expand(context, node, options[0], args, name, want)
        types = []
        for i, arg in enumerate(args):
            param = signatures[0][0][i][1]
            if param[0] == "typeof":
                types.append(("typeof", parse_type(arg, self.collector)))
            else:
                hint = param if len(options) == 1 else None
                types.append(self.expression(context, arg, hint))
        if any(t == ERROR for t in types):
            return ERROR
        for option, (params, output) in zip(options, signatures):
            generics = {}
            if all(p == t if p[0] == "typeof" else unify(p, t, generics) is not None
                   for (_, p), t in zip(params, types)):
                f.cur = ((node.aux.file, node.aux.start_line, node.aux.start_col)
                         if is_operator and node.aux is not None else (node.file, node.line, node.col))
                self.emit_all(context, node, option)
                result = subst(output, generics, default=None)
                if has_generic(result):
                    if want is not None:
                        unify(result, want, generics)
                    result = subst(result, generics, default="int")
                return result
        self.no_matching_overload(context, node, name, options, signatures, args, types, is_operator)

    def wrong_arity(self, node, name, signatures, args, is_operator):
        shown = f"`{name}`"
        arities = sorted({len(s[0]) for s in signatures})
        want_text = " or ".join(str(a) for a in arities)
        cands = [self.sig_text(name, *s) for s in signatures]
        span = node.aux if node.aux is not None and not is_operator else span_of(node)
        self.error(span, "E0005", f"{shown} takes {want_text} input{'s' if arities != [1] else ''} but {len(args)} "
                   f"{'was' if len(args) == 1 else 'were'} given",
                   label=f"expected {want_text}, found {len(args)}",
                   notes=["signature: " + "\n           ".join(cands)] if cands else None,
                   help="check how many inputs the function needs")

    def no_matching_overload(self, context, node, name, options, signatures, args, types, is_operator):
        def tname(t):
            return f"types.{show(t[1])}" if t[0] == "typeof" else show(t)
        found = [tname(t) for t in types]
        cands = [self.sig_text(name, *s) for s in signatures]
        if is_operator:
            if node.kind == "binary":
                lhs, rhs = node.items
                labels = [Label(span_of(lhs), f"`{found[0]}`"), Label(span_of(rhs), f"`{found[1]}`")]
                op = node.value
                help_, sugg = None, None
                pair = (types[0], types[1])
                if op == "+" and "string" in pair and pair[0] != pair[1] and all(t in ("int", "bool", "float", "string") for t in pair):
                    bad = lhs if pair[0] != "string" else rhs
                    rep = f"types.cast({self.src(bad)}, types.string)"
                    help_ = "`+` joins two strings or adds two numbers; convert the other side with `types.cast`"
                    sugg = Suggestion(span_of(bad), rep, "convert it to a string first")
                elif "int" in pair and "float" in pair:
                    bad = lhs if pair[0] == "int" else rhs
                    rep = f"types.cast({self.src(bad)}, types.float)"
                    help_ = "ints and floats cannot be mixed; convert the int with `types.cast(x, types.float)`"
                    sugg = Suggestion(span_of(bad), rep, "convert the int to a float")
                elif op in ("&&", "||"):
                    help_ = f"`{op}` needs two `bool` values; compare numbers first, e.g. `x != 0`"
                elif op in ("<", ">", "<=", ">=") and "string" in pair:
                    help_ = "strings cannot be ordered with `<` or `>`; only `==` and `!=` work on strings"
                elif types[0] != types[1]:
                    help_ = "both sides of an operator must have the same type; Mingle never converts implicitly"
                self.error(aux_span(node), "E0004", f"cannot apply `{op}` to `{found[0]}` and `{found[1]}`",
                           label=f"`{op}` does not work on these types", labels=labels,
                           notes=["`" + op + "` is available for:\n  " + "\n  ".join(
                               f"{show(s[0][0][1])} {op} {show(s[0][1][1])}  ->  {show(s[1])}" for s in signatures)],
                           help=help_, suggestion=sugg)
            operand = node.items[0]
            self.error(aux_span(node), "E0004", f"cannot apply `{node.value}` to `{found[0]}`",
                       label=f"`{node.value}` does not work on a `{found[0]}`",
                       labels=[Label(span_of(operand), f"`{found[0]}`")],
                       notes=["available for: " + ", ".join(show(s[0][0][1]) for s in signatures)])
        if len(options) == 1:
            params, output = signatures[0]
            generics = {}
            for i, ((pname, p), t) in enumerate(zip(params, types)):
                if p[0] == "typeof":
                    continue
                if unify(p, t, generics) is None:
                    why = None
                    self.mismatch_arg(args[i], p, t, name, pname, cands[0], node)
        listing = "\n  ".join(cands)
        self.error(span_of(node), "E0005", f"no version of `{name}` accepts ({', '.join(found)})",
                   label="no matching version", labels=[],
                   notes=[f"`{name}` can be called as:\n  {listing}"],
                   help="check the types of the inputs; use `types.cast` to convert between types")

    def mismatch_arg(self, arg, want, got, name, pname, sig, call):
        help_, sugg = self.conversion_help(arg, want, got)
        self.error(arg, "E0004", f"mismatched types: expected `{show(want)}`, found `{show(got)}`",
                   label=f"expected `{show(want)}`, found `{show(got)}`",
                   labels=[Label(span_of(call.items[0]) if call.kind == "call" else span_of(call),
                                 f"in this call to `{name}`")],
                   notes=[f"signature: {sig}", f"input `{pname}` expects `{show(want)}`"],
                   help=help_, suggestion=sugg)

    def emit_all(self, context, node, intrinsic):
        for statement in intrinsic.items[3].items:
            call = statement.items[0]
            if callee(call) != "core.compiler.emit":
                self.error(node, "E0001", "an intrinsic may only contain core.compiler.emit",
                           label="invalid library definition",
                           notes=["this is a bug in a library file, not in your program"])
            context.function.emit(call.items[1].value, call.items[2].value if len(call.items) > 2 else 0)

    def expand(self, context, node, macro, args, name=None, want=None):
        params, output = signature(macro.items[1], macro.items[2], self.collector)
        if callee(macro) == "core.compiler.intrinsic":
            self.emit_all(context, node, macro)
            return output
        f = context.function
        arguments = {pname: (arg, type_) for (pname, type_), arg in zip(params, args)}
        generics, labels, jumps, origins = {}, {}, [], {}
        top, exited = None, False
        for statement in macro.items[3].items:
            call = statement.items[0]
            op, operands = callee(call), call.items[1:]
            if op == "core.compiler.splice":
                top = self.splice(context, *arguments[operands[0].value], generics, origins, name)
            elif op == "core.compiler.emit":
                f.emit(operands[0].value, operands[1].value if len(operands) > 1 else 0)
                top = {"PUSH_VOID": "void", "PUSH_BOOL": "bool"}.get(operands[0].value)
            elif op == "core.compiler.label":
                labels[operands[0].value] = len(f.code)
            elif op in ("core.compiler.jump", "core.compiler.jumpIfFalse"):
                jumps.append((f.emit("JUMP" if op.endswith(".jump") else "JUMP_IF_FALSE"), operands[0].value))
            elif op == "core.compiler.exitBlock":
                self.exit_block(context, node, top)
                exited = True
            else:
                self.error(node, "E0001", f"unsupported compiler operation `{op}`", label="invalid library definition",
                           notes=["this is a bug in a library file, not in your program"])
        for index, label in jumps:
            f.code[index][1] = labels[label]
        if exited:
            return "never"
        if has_generic(output):
            return subst(output, generics, default="void" if isinstance(output, tuple) and output[0] == "gen" else "int")
        return output

    def splice(self, context, arg, param, generics, origins, macro_name):
        wants_function = isinstance(param, tuple) and param[0] == "fn"
        result = param[2] if wants_function else param
        gname = result[1] if isinstance(result, tuple) and result[0] == "gen" else None
        known = generics.get(gname) if gname else result
        first_binding = gname is not None and gname not in generics
        if wants_function and arg.kind == "block":
            block = Block(known, inline=True, origin=origins.get(gname) if gname else None, macro=macro_name)
            context.blocks.append(block)
            if self.statements(context, arg.items):
                context.function.cur = (arg.file, arg.end_line, max(arg.end_col - 1, 1))
                context.function.emit("PUSH_VOID")
                self.exit_block(context, arg, "void")
            context.blocks.pop()
            for index in block.exits:
                context.function.code[index][1] = len(context.function.code)
            got = block.want or "never"
        elif wants_function:
            type_ = self.expression(context, arg)
            got = self.finish_call(context, arg, type_, ())
        else:
            got = self.expression(context, arg, known)
        if got == ERROR:
            return got
        if unify(result, got, generics) is None:
            expected = generics.get(gname) if gname else result
            self.error(arg, "E0004", f"mismatched types: expected `{show(expected)}`, found `{show(got)}`",
                       label=f"expected `{show(expected)}`, found `{show(got)}`")
        if first_binding and gname not in origins:
            origins[gname] = arg
        return got

    def exit_block(self, context, node, type_):
        block = context.blocks[-1]
        if type_ != "never":
            result = unify(block.want, type_, {})
            if result is None:
                self.bad_exit(node, block, type_)
            block.want = result
            if block.first_exit is None:
                block.first_exit = node
        if block.inline:
            block.exits.append(context.function.emit("JUMP"))
        else:
            context.function.emit("RET")

    def bad_exit(self, node, block, got):
        want = block.want
        if not block.inline:
            labels = []
            if block.origin is not None:
                labels.append(Label(span_of(block.origin), f"the function is declared to return `{show(want)}` here"))
            if got == "void":
                msg = f"this function must return a `{show(want)}`, but `std.quit()` / an empty exit gives no value"
                label = "gives no value"
                help_ = f"return a `{show(want)}` value here, or change the declared output type to `types.void`"
            elif want == "void":
                msg = f"this function returns nothing (`void`), but `return` gives a `{show(got)}`"
                label = f"returns a `{show(got)}`"
                help_ = (f"remove the value (use `std.quit();`), or change the declared output type to "
                         f"`types.{show(got)}`")
            else:
                msg = f"mismatched types: this function returns `{show(want)}`, but `return` gives `{show(got)}`"
                label = f"returns `{show(got)}`"
                arg = node.items[1] if node.kind == "call" and len(node.items) > 1 else node
                help_, sugg = self.conversion_help(arg, want, got)
                self.error(node, "E0004", msg, label=label, labels=labels, help=help_, suggestion=sugg)
            self.error(node, "E0004", msg, label=label, labels=labels, help=help_)
        if block.macro == "std.if" or block.macro is None:
            labels = []
            if block.origin is not None:
                labels.append(Label(span_of(block.origin), f"this branch gives `{show(want)}`"))
            help_ = None
            if got == "void":
                help_ = f"give this branch a value too, e.g. `{{ return(...); }}` of type `{show(want)}`"
            elif want == "void":
                help_ = f"make the other branch give a `{show(got)}` as well, or remove the values with `std.quit();`"
            self.error(node, "E0004", f"the branches of `std.if` give different types: `{show(want)}` and `{show(got)}`",
                       label=f"this branch gives `{show(got)}`", labels=labels,
                       notes=["`std.if` is an expression, so both branches must give the same type. "
                              "An empty block `{}` gives `void`."],
                       help=help_)
        self.error(node, "E0004", f"this block gives `{show(got)}`, but `{show(want)}` is expected",
                   label=f"gives `{show(got)}`")

    def tail_calls(self, function):
        code = function.code
        for start, (op, _) in enumerate(code):
            if op != "CALL":
                continue
            stack, i, seen = ["result"], start + 1, set()
            while i < len(code):
                next_op, arg = code[i]
                if next_op == "JUMP":
                    if i in seen:
                        break
                    seen.add(i)
                    i = arg
                    continue
                if next_op == "POP" and stack:
                    stack.pop()
                elif next_op == "PUSH_VOID":
                    stack.append("void")
                else:
                    if next_op == "RET" and stack and (
                            stack[-1] == "result" or start in function.void_calls):
                        code[start][0] = "TAILCALL"
                    break
                i += 1