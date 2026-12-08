"""Type checks and generates bytecode in one pass."""
from parser import CompileError, Node
from typesystem import parse_type, show, signature, unify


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
    """Where return() and std.quit() go."""
    def __init__(self, want, inline):
        self.want, self.inline = want, inline
        self.exits = []          # jumps to patch (inline blocks only)


class Context:
    def __init__(self, function, mutable, user):
        self.function, self.mutable, self.user = function, mutable, user
        self.scopes = [{}]       # name -> (slot, type, is_cell)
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


def fail(node, message):
    raise CompileError(f"{node.file}:{node.line}: {message}")


def walk(node):
    yield node
    for child in node.items:
        yield from walk(child)


def callee(node):
    if node.kind == "call" and node.items[0].kind == "name":
        return node.items[0].value


class Compiler:
    def __init__(self, program):
        self.program = program
        self.constants, self.functions = [], []
        self.indexes, self.queue, self.errors = {}, [], []

    # ---------- top level ----------
    def compile(self):
        entry = self.program.globals.get("std.entry")
        if not entry:
            raise CompileError("no entry point: add 'types.function std.entry = main;'")

        # Compile every other top-level function first
        for name in self.program.user:
            if name != "std.entry":
                node = self.program.globals[name][0]
                if callee(node.items[1]) != "std.function":
                    fail(node, "top-level values must be std.function(...)")
                self.global_function(name)

        # Handle std.entry — either a name or a direct std.function(...)
        decl = entry[-1]
        rhs = decl.items[1]

        if rhs.kind == "name":
            index, type_ = self.global_function(rhs.value, rhs)
        elif callee(rhs) == "std.function":
            params, output, body = self.function_parts(rhs)
            index, type_ = self.new_function("<entry>", params, output, body, [], True)
        else:
            fail(rhs, "std.entry must be a function name or a std.function(...) expression")

        if type_[1]:  # has parameters
            fail(rhs, "the entry function cannot take inputs")

        while self.queue:
            self.queue.pop(0)()
        if self.errors:
            raise CompileError("\n".join(self.errors))
        for function in self.functions:
            self.tail_calls(function)
        return index

    def global_function(self, name, at=None):
        decls = self.program.globals.get(name)
        if not decls or callee(decls[0].items[1]) != "std.function":
            fail(at or decls[0], f"'{name}' is not a function")
        if name not in self.indexes:
            value = decls[0].items[1]
            params, output, body = self.function_parts(value)
            self.indexes[name] = self.new_function(name, params, output, body, [], value.file.endswith(".mgl"))
        return self.indexes[name]

    def function_parts(self, value):
        if len(value.items) != 4 or value.items[3].kind != "block":
            fail(value, "expected std.function((inputs), output, { body })")
        params, output = signature(value.items[1], value.items[2])
        return params, output, value.items[3]

    def new_function(self, name, params, output, body, captures, user):
        """Reserve an index now, compile the body later (unless the output must be inferred)."""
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
                    self.errors.append(f"{body.file}:{body.line}: '{name}' must return {show(block.want)}")
                block.want = block.want or "void"
                function.emit("PUSH_VOID")
                function.emit("RET")

        if output is None:
            build()
        else:
            self.queue.append(build)
        return index, ("fn", tuple(t for _, t in params), block.want or "never")

    # ---------- statements ----------
    def statements(self, context, statements):
        """Compile statements; return False if the end cannot be reached."""
        context.scopes.append({})
        reachable = True
        for statement in statements:
            depth = len(context.blocks), len(context.scopes)
            try:
                reachable = self.statement(context, statement)
            except CompileError as error:
                self.errors.append(str(error))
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
                fail(node, f"'{node.value}' is not a local variable")
            self.expect(context, node.items[0], local[1])
            f.emit("LOAD", local[0])
            f.emit("CELL_SET")
        elif node.kind == "assign_index":
            index_node = node.items[0]
            value_node = node.items[1]
            obj_type = self.expression(context, index_node.items[0])
            if isinstance(obj_type, tuple) and obj_type[0] == "array":
                self.expect(context, index_node.items[1], "int")
                self.expect(context, value_node, obj_type[1])
                f.emit("ARR_SET")
            elif isinstance(obj_type, tuple) and obj_type[0] == "struct":
                index = index_node.items[1]
                if index.kind != "str":
                    fail(node, "struct field must be a string")
                name = index.value
                for i, (n, t) in enumerate(obj_type[1]):
                    if n == name:
                        self.expect(context, value_node, t)
                        f.emit("SET", i)
                        return
                fail(node, f"struct has no field '{name}'")
            else:
                fail(node, "only arrays and structs support element assignment")
        else:
            type_ = self.expression(context, node.items[0], statement=True)
            if type_ == "never":
                return False
            if type_ != "void":
                fail(node, f"the {show(type_)} value is ignored")
            f.emit("POP")
        return True

    def declaration(self, context, node):
        f, name = context.function, node.value
        type_node, value = node.items
        if name in context.scopes[-1]:
            fail(node, f"'{name}' is already declared")
        is_function = type_node.kind == "name" and type_node.value == "types.function"
        declared = None if is_function else parse_type(type_node)
        recursive = any(n.kind == "name" and n.value == name for n in walk(value))
        cell = name in context.mutable or recursive
        if cell:
            if is_function and callee(value) == "std.function":
                params, output, _ = self.function_parts(value)
                declared = ("fn", tuple(t for _, t in params), output)
            if declared is None:
                fail(node, "write the full types.function((inputs), output) type here")
            slot = context.declare(name, declared, True)
            f.emit("NEW_CELL", slot)
            self.expect(context, value, declared)
            f.emit("LOAD", slot)
            f.emit("CELL_SET")
        else:
            actual = self.expect(context, value, declared)
            if is_function and (isinstance(actual, str) or actual[0] != "fn"):
                fail(node, f"expected a function, got {show(actual)}")
            f.emit("STORE", context.declare(name, actual, False))

    # ---------- expressions ----------
    def expect(self, context, node, want):
        got = self.expression(context, node, want)
        result = unify(want, got, {})
        if result is None:
            fail(node, f"expected {show(want)}, got {show(got)}")
        if got == "never":
            fail(node, "this never produces a value")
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
        if isinstance(value, str): return "string"
        if isinstance(value, float): return "float"
        return "int"

    def expression(self, context, node, want=None, statement=False):
        f = context.function
        if node.kind == "float":
            return self.constant(context, node.value)
        if node.kind == "int":
            if node.value >= 2 ** 63:
                fail(node, "number is too large")
            return self.constant(context, node.value)
        if node.kind == "str":
            return self.constant(context, node.value)
        if node.kind == "name":
            return self.name(context, node)
        if node.kind == "block":
            fn = want if isinstance(want, tuple) and want[0] == "fn" else ("fn", (), None)
            if fn[1]:
                fail(node, "a bare block takes no inputs; use std.function")
            return self.closure(context, [], fn[2], node)
        if node.kind == "index":
            obj_type = self.expression(context, node.items[0])
            index = node.items[1]
            if isinstance(obj_type, str):
                fail(node, "only tuples and arrays can be indexed")
            elif obj_type[0] == "tuple":
                if index.kind != "int" or index.value >= len(obj_type[1]):
                    fail(node, "a tuple index must be a constant that is in range")
                f.emit("GET", index.value)
                return obj_type[1][index.value]
            elif obj_type[0] == "array":
                self.expect(context, index, "int")
                f.emit("ARR_GET")
                return obj_type[1]
            elif obj_type[0] == "struct":
                if index.kind != "str":
                    fail(node, "struct field must be a string")
                name = index.value
                for i, (n, t) in enumerate(obj_type[1]):
                    if n == name:
                        f.emit("GET", i)
                        return t
                fail(node, f"struct has no field '{name}'")
            fail(node, "only tuples, arrays and structs can be indexed")
        if node.kind == "unary" and node.value == "-" and node.items[0].kind == "float":
            return self.constant(context, -node.items[0].value)
        if node.kind == "unary" and node.value == "-" and node.items[0].kind == "int":
            if node.items[0].value > 2 ** 63:
                fail(node, "number is too large")
            return self.constant(context, -node.items[0].value)
        if node.kind in ("binary", "unary"):
            options = [o for o in self.program.operators.get(node.value, [])
                       if len(signature(o.items[1], o.items[2])[0]) == len(node.items)]
            if not options:
                fail(node, f"unknown operator '{node.value}'")
            return self.apply(context, node, node.value, options, node.items, statement)
        if node.kind == "call":
            return self.call(context, node, want, statement)
        fail(node, "this is not a value")

    def name(self, context, node):
        f, name = context.function, node.value
        local = context.lookup(name)
        if local:
            f.emit("LOAD", local[0])
            if local[2]:
                f.emit("CELL_GET")
            return local[1]
        if context.user and name.startswith("core."):
            fail(node, ".mgl files cannot access core")
        decls = self.program.globals.get(name)
        if not decls:
            fail(node, f"unknown name '{name}'")
        value = decls[0].items[1]
        if callee(value) == "std.function":
            index, type_ = self.global_function(name, node)
            f.emit("PUSH_FUNC", index)
            return type_
        if callee(value) == "core.compiler.intrinsic" and len(value.items) == 4 \
                and decls[0].items[0].value != "types.function":
            return self.expand(context, node, value, ())
        fail(node, f"'{name}' cannot be used as a value")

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
                fail(node, "wrong number of tuple values")
            parts = tuple(self.expect(context, a, w) for a, w in zip(args, wanted))
            f.emit("MAKE_TUPLE", len(args))
            return ("tuple", parts)
        if name == "types.struct":
            if isinstance(want, tuple) and want[0] == "struct":
                fields = want[1]
                if len(args) != len(fields):
                    fail(node, "wrong number of struct fields")
                named_args = [a for a in args if a.kind == "assign"]
                pos_args = [a for a in args if a.kind != "assign"]
                if named_args and pos_args:
                    fail(node, "cannot mix named and positional struct fields")
                if named_args:
                    arg_dict = {a.value: a.items[0] for a in args}
                    for n, t in fields:
                        if n not in arg_dict:
                            fail(node, f"missing struct field '{n}'")
                        self.expect(context, arg_dict[n], t)
                else:
                    for a, (n, t) in zip(args, fields):
                        self.expect(context, a, t)
                f.emit("MAKE_TUPLE", len(fields))
                return want
            fail(node, "struct type cannot be inferred")
        if name and not context.lookup(name):
            if context.user and name.startswith("core."):
                fail(node, ".mgl files cannot access core")
            decls = self.program.globals.get(name, [])
            options = [d.items[1] for d in decls
                       if callee(d.items[1]) in ("core.compiler.intrinsic", "core.compiler.macro")]
            if options:
                return self.apply(context, node, name, options, args, statement)
        type_ = self.expression(context, node.items[0])
        return self.finish_call(context, node, type_, args)

    def finish_call(self, context, node, type_, args):
        if isinstance(type_, str) or type_[0] != "fn":
            fail(node, f"cannot call a {show(type_)}")
        if len(args) != len(type_[1]):
            fail(node, f"expected {len(type_[1])} inputs, got {len(args)}")
        for arg, param in zip(args, type_[1]):
            self.expect(context, arg, param)
        index = context.function.emit("CALL", len(args))
        if type_[2] == "void":
            context.function.void_calls.add(index)
        return type_[2]

    # ---------- core.compiler ----------
    def apply(self, context, node, name, options, args, statement):
        """Pick an overload of an operator, intrinsic or macro and expand it."""
        kind = callee(options[0])
        if kind == "std.function":
            params, output, body = self.function_parts(options[0])
            index, type_ = self.new_function(name, params, output, body, [], False)
            context.function.emit("PUSH_FUNC", index)
            return self.finish_call(context, node, type_, args)
        signatures = [signature(o.items[1], o.items[2]) for o in options]
        if any(len(s[0]) != len(args) for s in signatures):
            fail(node, f"wrong number of inputs for '{name}'")
        if kind == "core.compiler.macro":
            if name in ("return", "std.quit") and not statement:
                fail(node, f"{name}() must be a statement of its own")
            return self.expand(context, node, options[0], args)
        types = []
        for i, arg in enumerate(args):
            param = signatures[0][0][i][1]
            if param[0] == "typeof":
                types.append(("typeof", parse_type(arg)))
            else:
                hint = param if len(options) == 1 else None
                types.append(self.expression(context, arg, hint))
        for option, (params, output) in zip(options, signatures):
            generics = {}
            if all(p == t if p[0] == "typeof" else unify(p, t, generics) is not None
                   for (_, p), t in zip(params, types)):
                self.emit_all(context, node, option)
                return output
        fail(node, f"'{name}' does not accept ({', '.join(show(t[1] if t[0] == 'typeof' else t) for t in types)})")

    def emit_all(self, context, node, intrinsic):
        for statement in intrinsic.items[3].items:
            call = statement.items[0]
            if callee(call) != "core.compiler.emit":
                fail(node, "an intrinsic may only contain core.compiler.emit")
            context.function.emit(call.items[1].value, call.items[2].value if len(call.items) > 2 else 0)

    def expand(self, context, node, macro, args):
        """Run a macro (or constant) body at the call site."""
        params, output = signature(macro.items[1], macro.items[2])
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
                fail(node, f"unsupported compiler operation {op}")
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
            fail(arg, f"expected {show(generics.get(result[1]) if result[0] == 'gen' else result)}, got {show(got)}")
        return got

    def exit_block(self, context, node, type_):
        block = context.blocks[-1]
        if type_ != "never":
            result = unify(block.want, type_, {})
            if result is None:
                fail(node, f"this block gives {show(block.want)}, but here it gives {show(type_)}")
            block.want = result
        if block.inline:
            block.exits.append(context.function.emit("JUMP"))
        else:
            context.function.emit("RET")

    def tail_calls(self, function):
        """A CALL whose result goes straight to RET becomes TAILCALL."""
        code = function.code
        for start, (op, _) in enumerate(code):
            if op != "CALL":
                continue
            stack, i = ["result"], start + 1
            visited = set()
            while i < len(code):
                if i in visited:
                    break  # Prevent infinite loops from backward jumps (e.g., std.while)
                visited.add(i)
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