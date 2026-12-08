from parser import Node, DiagnosticError
from typesystem import parse_type, show, signature, unify
from diagnostics import DiagnosticCollector, Span

def fail(node, message, code="E0001", collector=None, **kwargs):
    if collector:
        span = Span(file=node.file, start_line=node.start_line, start_col=node.start_col, 
                    end_line=node.end_line, end_col=node.end_col)
        collector.error(code, span=span, message=message, **kwargs)
        raise DiagnosticError(collector.diagnostics)
    else:
        raise Exception(f"{node.file}:{node.start_line}: {message}")

class Function:
    def __init__(self, name, args=0, captures=0):
        self.name, self.args, self.captures = name, args, captures
        self.slots = args + captures
        self.code = []
        self.void_calls = set()

    def emit(self, op, arg=0):
        self.code.append([op, arg])
        return len(self.code) - 1

class Block:
    def __init__(self, want, inline):
        self.want, self.inline = want, inline
        self.exits = []

class Context:
    def __init__(self, function, mutable, user):
        self.function, self.mutable, self.user = function, mutable, user
        self.scopes = [{}]
        self.blocks = []

    def lookup(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]

    def declare(self, name, type_, cell):
        slot = self.function.slots
        self.function.slots += 1
        self.scopes[-1][name] = (slot, type_, cell)
        return slot

def walk(node):
    yield node
    for child in node.items:
        yield from walk(child)

def callee(node):
    if node.kind == "call" and node.items[0].kind == "name":
        return node.items[0].value

class Compiler:
    def __init__(self, program, collector: DiagnosticCollector):
        self.program = program
        self.collector = collector
        self.constants, self.functions = [], []
        self.indexes, self.queue = {}, []

    def compile(self):
        entry = self.program.globals.get("std.entry")
        if not entry:
            self.collector.error("E0010", message="No entry point found.")
            self.collector.raise_if_errors()

        for name in self.program.user:
            if name != "std.entry":
                node = self.program.globals[name][0]
                if callee(node.items[1]) != "std.function":
                    fail(node, "Top-level values must be std.function(...)", "E0030", self.collector)
                self.global_function(name)

        decl = entry[-1]
        rhs = decl.items[1]

        if rhs.kind == "name":
            index, type_ = self.global_function(rhs.value, rhs)
        elif callee(rhs) == "std.function":
            params, output, body = self.function_parts(rhs)
            index, type_ = self.new_function("<entry>", params, output, body, [], True)
        else:
            fail(rhs, "std.entry must be a function name or a std.function(...) expression", "E0029", self.collector)

        if type_[1]:
            fail(rhs, "The entry function cannot take inputs.", "E0028", self.collector)

        while self.queue:
            self.queue.pop(0)()
        self.collector.raise_if_errors()
        for function in self.functions:
            self.tail_calls(function)
        return index

    def global_function(self, name, at=None):
        decls = self.program.globals.get(name)
        if not decls or callee(decls[0].items[1]) != "std.function":
            fail(at or decls[0], f"'{name}' is not a function", "E0002", self.collector, name=name)
        if name not in self.indexes:
            value = decls[0].items[1]
            params, output, body = self.function_parts(value)
            self.indexes[name] = self.new_function(name, params, output, body, [], value.file.endswith(".mgl"))
        return self.indexes[name]

    def function_parts(self, value):
        if len(value.items) != 4 or value.items[3].kind != "block":
            fail(value, "expected std.function((inputs), output, { body })", "E0003", self.collector)
        params, output = signature(value.items[1], value.items[2], self.collector)
        return params, output, value.items[3]

    def new_function(self, name, params, output, body, captures, user):
        index = len(self.functions)
        function = Function(name, len(params), len(captures))
        self.functions.append(function)
        mutable = {n.value for n in walk(body) if n.kind == "assign"}
        context = Context(function, mutable, user)
        for slot, (param, type_) in enumerate(params):
            context.scopes[0][param] = (slot, type_, False)
        for offset, (captured, type_, cell) in enumerate(captures):
            context.scopes[0].setdefault(captured, (len(params) + offset, type_, cell))
        block = Block(output, inline=False)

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
                    fail(body, f"'{name}' must return {show(block.want)}", "E0021", self.collector, expected=show(block.want))
                block.want = block.want or "void"
                function.emit("PUSH_VOID")
                function.emit("RET")

        if output is None:
            build()
        else:
            self.queue.append(build)
        return index, ("fn", tuple(t for _, t in params), block.want or "never")

    def statements(self, context, statements):
        context.scopes.append({})
        reachable = True
        for statement in statements:
            depth = len(context.blocks), len(context.scopes)
            try:
                reachable = self.statement(context, statement)
            except DiagnosticError:
                del context.blocks[depth[0]:], context.scopes[depth[1]:]
            if not reachable:
                break
        context.scopes.pop()
        return reachable

    def statement(self, context, node):
        f = context.function
        if node.kind == "decl":
            self.declaration(context, node)
        elif node.kind == "assign":
            local = context.lookup(node.value)
            if not local:
                fail(node, f"'{node.value}' is not a local variable", "E0002", self.collector, name=node.value)
            self.expect(context, node.items[0], local[1])
            f.emit("LOAD", local[0])
            f.emit("CELL_SET")
        elif node.kind == "assign_index":
            index_node = node.items[0]
            value_node = node.items[1]
            obj_type = self.expression(context, index_node.items[0])
            if obj_type == "array":
                self.expect(context, index_node.items[1], "int")
                self.expect(context, value_node, "int")
                f.emit("ARR_SET")
            elif isinstance(obj_type, tuple) and obj_type[0] == "array":
                self.expect(context, index_node.items[1], "int")
                self.expect(context, value_node, obj_type[1])
                f.emit("ARR_SET")
            else:
                fail(node, "only arrays support element assignment", "E0014", self.collector)
        else:
            type_ = self.expression(context, node.items[0], statement=True)
            if type_ == "never":
                return False
            if type_ != "void":
                fail(node, "This expression produces a '{type}', but its value is ignored.", "E0007", self.collector, type=show(type_))
            f.emit("POP")
        return True

    def declaration(self, context, node):
        f, name = context.function, node.value
        type_node, value = node.items
        if name in context.scopes[-1]:
            fail(node, f"'{name}' is already declared", "E0009", self.collector, name=name)
        is_function = type_node.kind == "name" and type_node.value == "types.function"
        declared = None if is_function else parse_type(type_node, self.collector)
        recursive = any(n.kind == "name" and n.value == name for n in walk(value))
        cell = name in context.mutable or recursive
        if cell:
            if is_function and callee(value) == "std.function":
                params, output, _ = self.function_parts(value)
                declared = ("fn", tuple(t for _, t in params), output)
            if declared is None:
                fail(node, "This declaration requires an explicit function type.", "E0003", self.collector)
            slot = context.declare(name, declared, True)
            f.emit("NEW_CELL", slot)
            self.expect(context, value, declared)
            f.emit("LOAD", slot)
            f.emit("CELL_SET")
        else:
            actual = self.expect(context, value, declared)
            if is_function and (isinstance(actual, str) or actual[0] != "fn"):
                fail(node, f"expected a function, got {show(actual)}", "E0004", self.collector, expected="function", found=show(actual))
            f.emit("STORE", context.declare(name, actual, False))

    def expect(self, context, node, want):
        got = self.expression(context, node, want)
        result = unify(want, got, {})
        if result is None:
            fail(node, "Expected '{expected}', found '{found}'.", "E0004", self.collector, expected=show(want), found=show(got))
        if got == "never":
            fail(node, "this never produces a value", "E0004", self.collector)
        return result

    def constant(self, context, value):
        key = (type(value), value)
        for i, existing in enumerate(self.constants):
            if (type(existing), existing) == key:
                break
        else:
            i = len(self.constants)
            self.constants.append(value)
        context.function.emit("PUSH_CONST", i)
        return "string" if isinstance(value, str) else "int"

    def expression(self, context, node, want=None, statement=False):
        f = context.function
        if node.kind == "int":
            if node.value >= 2 ** 63:
                fail(node, "Number is too large.", "E0017", self.collector)
            return self.constant(context, node.value)
        if node.kind == "str":
            return self.constant(context, node.value)
        if node.kind == "name":
            return self.name(context, node)
        if node.kind == "block":
            fn = want if isinstance(want, tuple) and want[0] == "fn" else ("fn", (), None)
            if fn[1]:
                fail(node, "A bare block takes no inputs; use std.function.", "E0016", self.collector)
            return self.closure(context, [], fn[2], node)
        if node.kind == "index":
            obj_type = self.expression(context, node.items[0])
            index = node.items[1]
            if isinstance(obj_type, str):
                if obj_type != "array":
                    fail(node, "Only tuples and arrays can be indexed.", "E0014", self.collector)
                self.expect(context, index, "int")
                f.emit("ARR_GET")
                return "int"
            if obj_type[0] == "tuple":
                if index.kind != "int" or index.value >= len(obj_type[1]):
                    fail(node, "A tuple index must be a constant that is in range.", "E0013", self.collector)
                f.emit("GET", index.value)
                return obj_type[1][index.value]
            if obj_type[0] == "array":
                self.expect(context, index, "int")
                f.emit("ARR_GET")
                return obj_type[1]
            fail(node, "Only tuples and arrays can be indexed.", "E0014", self.collector)
        if node.kind == "unary" and node.value == "-" and node.items[0].kind == "int":
            if node.items[0].value > 2 ** 63:
                fail(node, "Number is too large.", "E0017", self.collector)
            return self.constant(context, -node.items[0].value)
        if node.kind in ("binary", "unary"):
            options = [o for o in self.program.operators.get(node.value, [])
                       if len(signature(o.items[1], o.items[2])[0]) == len(node.items)]
            if not options:
                fail(node, f"Unknown operator '{node.value}'.", "E0012", self.collector, operator=node.value)
            return self.apply(context, node, node.value, options, node.items, statement)
        if node.kind == "call":
            return self.call(context, node, want, statement)
        fail(node, "This is not a value.", "E0001", self.collector)

    def name(self, context, node):
        f, name = context.function, node.value
        local = context.lookup(name)
        if local:
            f.emit("LOAD", local[0])
            if local[2]:
                f.emit("CELL_GET")
            return local[1]
        if context.user and name.startswith("core."):
            fail(node, ".mgl files cannot access core.", "E0011", self.collector)
        decls = self.program.globals.get(name)
        if not decls:
            fail(node, "The name '{name}' has not been declared or imported in this scope.", "E0002", self.collector, name=name)
        value = decls[0].items[1]
        if callee(value) == "std.function":
            index, type_ = self.global_function(name, node)
            f.emit("PUSH_FUNC", index)
            return type_
        if callee(value) == "core.compiler.intrinsic" and len(value.items) == 4 \
                and decls[0].items[0].value != "types.function":
            return self.expand(context, node, value, ())
        fail(node, "'{name}' cannot be used as a value.", "E0015", self.collector, name=name)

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
                fail(node, "Wrong number of tuple values.", "E0005", self.collector, expected=len(wanted), found=len(args))
            parts = tuple(self.expect(context, a, w) for a, w in zip(args, wanted))
            f.emit("MAKE_TUPLE", len(args))
            return ("tuple", parts)
        if name and not context.lookup(name):
            if context.user and name.startswith("core."):
                fail(node, ".mgl files cannot access core.", "E0011", self.collector)
            decls = self.program.globals.get(name, [])
            options = [d.items[1] for d in decls
                       if callee(d.items[1]) in ("core.compiler.intrinsic", "core.compiler.macro")]
            if options:
                return self.apply(context, node, name, options, args, statement)
        type_ = self.expression(context, node.items[0])
        return self.finish_call(context, node, type_, args)

    def finish_call(self, context, node, type_, args):
        if isinstance(type_, str) or type_[0] != "fn":
            fail(node, f"Cannot call a {show(type_)}.", "E0005", self.collector)
        if len(args) != len(type_[1]):
            fail(node, "Expected {expected} inputs, got {found}.", "E0005", self.collector, expected=len(type_[1]), found=len(args))
        for arg, param in zip(args, type_[1]):
            self.expect(context, arg, param)
        index = context.function.emit("CALL", len(args))
        if type_[2] == "void":
            context.function.void_calls.add(index)
        return type_[2]

    def apply(self, context, node, name, options, args, statement):
        kind = callee(options[0])
        if kind == "std.function":
            params, output, body = self.function_parts(options[0])
            index, type_ = self.new_function(name, params, output, body, [], False)
            context.function.emit("PUSH_FUNC", index)
            return self.finish_call(context, node, type_, args)
        signatures = [signature(o.items[1], o.items[2], self.collector) for o in options]
        if any(len(s[0]) != len(args) for s in signatures):
            fail(node, f"Wrong number of inputs for '{name}'.", "E0005", self.collector, name=name)
        if kind == "core.compiler.macro":
            if name in ("return", "std.quit") and not statement:
                fail(node, f"{name}() must be a statement of its own.", "E0018", self.collector, name=name)
            return self.expand(context, node, options[0], args)
        types = []
        for i, arg in enumerate(args):
            param = signatures[0][0][i][1]
            if param[0] == "typeof":
                types.append(("typeof", parse_type(arg, self.collector)))
            else:
                hint = param if len(options) == 1 else None
                types.append(self.expression(context, arg, hint))
        for option, (params, output) in zip(options, signatures):
            generics = {}
            if all(p == t if p[0] == "typeof" else unify(p, t, generics) is not None
                   for (_, p), t in zip(params, types)):
                self.emit_all(context, node, option)
                return output
        fail(node, "'{name}' does not accept ({types}).", "E0024", self.collector, name=name, types=", ".join(show(t[1] if t[0] == 'typeof' else t) for t in types))

    def emit_all(self, context, node, intrinsic):
        for statement in intrinsic.items[3].items:
            call = statement.items[0]
            if callee(call) != "core.compiler.emit":
                fail(node, "An intrinsic may only contain core.compiler.emit.", "E0025", self.collector)
            context.function.emit(call.items[1].value, call.items[2].value if len(call.items) > 2 else 0)

    def expand(self, context, node, macro, args):
        params, output = signature(macro.items[1], macro.items[2], self.collector)
        if callee(macro) == "core.compiler.intrinsic":
            self.emit_all(context, node, macro)
            return output
        f = context.function
        arguments = {name: (arg, type_) for (name, type_), arg in zip(params, args)}
        generics, labels, jumps = {}, {}, []
        top, exited = None, False
        for statement in macro.items[3].items:
            call = statement.items[0]
            op, operands = callee(call), call.items[1:]
            if op == "core.compiler.splice":
                top = self.splice(context, *arguments[operands[0].value], generics)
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
                fail(node, f"Unsupported compiler operation {op}.", "E0019", self.collector, op=op)
        for index, label in jumps:
            f.code[index][1] = labels[label]
        if exited:
            return "never"
        if isinstance(output, tuple) and output[0] == "gen":
            return generics.get(output[1], "void")
        return output

    def splice(self, context, arg, param, generics):
        wants_function = isinstance(param, tuple) and param[0] == "fn"
        result = param[2] if wants_function else param
        known = generics.get(result[1]) if result[0] == "gen" else result
        if wants_function and arg.kind == "block":
            block = Block(known, inline=True)
            context.blocks.append(block)
            if self.statements(context, arg.items):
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
        if unify(result, got, generics) is None:
            fail(arg, "This block gives '{expected}', but here it gives '{found}'.", "E0020", self.collector, expected=show(generics.get(result[1]) if result[0] == 'gen' else result), found=show(got))
        return got

    def exit_block(self, context, node, type_):
        block = context.blocks[-1]
        if type_ != "never":
            result = unify(block.want, type_, {})
            if result is None:
                fail(node, "This block gives '{expected}', but here it gives '{found}'.", "E0020", self.collector, expected=show(block.want), found=show(type_))
            block.want = result
        if block.inline:
            block.exits.append(context.function.emit("JUMP"))
        else:
            context.function.emit("RET")

    def tail_calls(self, function):
        code = function.code
        for start, (op, _) in enumerate(code):
            if op != "CALL":
                continue
            stack, i = ["result"], start + 1
            while i < len(code):
                next_op, arg = code[i]
                if next_op == "JUMP":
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