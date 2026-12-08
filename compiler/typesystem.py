"""Type values: 'int' 'string' 'bool' 'void' 'never', or a tuple tagged tuple/fn/gen."""
from parser import CompileError


def show(t):
    if isinstance(t, str):
        return t
    if t[0] == "struct":
        return f"struct({', '.join(f'{n}={show(t_)}' for n, t_ in t[1])})"
    if t[0] == "tuple":
        return f"tuple({', '.join(map(show, t[1]))})"
    if t[0] == "fn":
        out = "?" if t[2] is None else show(t[2])
        return f"function(({', '.join(map(show, t[1]))}), {out})"
    if t[0] == "array":
        return f"array({show(t[1])})"
    return t[1]


def unify(want, got, generics):
    """Return the concrete type if 'got' fits 'want', else None."""
    if want is None or got == "never":
        return got if want is None else want
    if isinstance(want, tuple) and want[0] == "gen":
        if want[1] not in generics:
            generics[want[1]] = got
            return got
        return unify(generics[want[1]], got, generics)
    if isinstance(want, str) or isinstance(got, str):
        return got if want == got else None
    if want[0] != got[0]:
        return None
    if want[0] == "array":
        return ("array", unify(want[1], got[1], generics))
    if len(want[1]) != len(got[1]):
        return None
    parts = [unify(w, g, generics) for w, g in zip(want[1], got[1])]
    if None in parts:
        return None
    if want[0] == "tuple":
        return ("tuple", tuple(parts))
    result = unify(want[2], got[2], generics)
    return None if result is None else ("fn", tuple(parts), result)


def parse_type(node):
    if node.kind == "name":
        if node.value in ("types.int", "types.string", "types.bool", "types.void", "types.float"):
            return node.value[6:]
    elif node.kind == "call" and node.items[0].kind == "name":
        name, args = node.items[0].value, node.items[1:]
        if name == "types.struct":
            fields = []
            for arg in args:
                if arg.kind == "assign":
                    fields.append((arg.value, parse_type(arg.items[0])))
                else:
                    raise CompileError(f"{node.file}:{node.line}: struct fields must be name=type")
            return ("struct", tuple(fields))
        if name == "types.tuple":
            return ("tuple", tuple(parse_type(a) for a in args))
        if name == "types.function" and len(args) == 2:
            inputs = args[0].items if args[0].kind == "group" else (args[0],)
            params = tuple(parse_type(i.items[0] if i.kind == "param" else i) for i in inputs)
            return ("fn", params, parse_type(args[1]))
        if name == "types.array" and len(args) == 1:
            return ("array", parse_type(args[0]))
        if name == "core.compiler.generic":
            return ("gen", args[0].value)
    raise CompileError(f"{node.file}:{node.line}: not a supported type "
                       "(function parameters need types.function((inputs), output))")


def signature(inputs, output):
    items = inputs.items if inputs.kind == "group" else (inputs,)
    params = []
    for item in items:
        if item.kind != "param":
            raise CompileError(f"{item.file}:{item.line}: parameters are written 'type name'")
        kind = item.items[0]
        if kind.kind == "call" and kind.items[0].value == "core.compiler.typeOf":
            params.append((item.value, ("typeof", parse_type(kind.items[1]))))
        else:
            params.append((item.value, parse_type(kind)))
    return params, parse_type(output)
