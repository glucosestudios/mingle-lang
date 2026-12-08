"""Type values: 'int' 'string' 'bool' 'void' 'never', or a tuple tagged tuple/fn/gen."""
from diagnostics import DiagnosticError, Span

def show(t):
    if isinstance(t, str):
        return t
    if t[0] == "tuple":
        return f"tuple({', '.join(map(show, t[1]))})"
    if t[0] == "fn":
        out = "?" if t[2] is None else show(t[2])
        return f"function(({', '.join(map(show, t[1]))}), {out})"
    if t[0] == "array":
        return f"array({show(t[1])})"
    return t[1]

def unify(want, got, generics):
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

def fail_type(node, message, code, collector, **kwargs):
    span = Span(file=node.file, start_line=node.start_line, start_col=node.start_col, 
                end_line=node.end_line, end_col=node.end_col)
    collector.error(code, span=span, message=message, **kwargs)
    raise DiagnosticError(collector.diagnostics)

def parse_type(node, collector=None):
    if node.kind == "name":
        if node.value in ("types.int", "types.string", "types.bool", "types.void", "types.array",
                          "types.float", "types.threadHandle", "types.mutex"):
            return node.value[6:]
    elif node.kind == "call" and node.items[0].kind == "name":
        name, args = node.items[0].value, node.items[1:]
        if name == "types.tuple":
            return ("tuple", tuple(parse_type(a, collector) for a in args))
        if name == "types.function" and len(args) == 2:
            inputs = args[0].items if args[0].kind == "group" else (args[0],)
            params = tuple(parse_type(i.items[0] if i.kind == "param" else i, collector) for i in inputs)
            return ("fn", params, parse_type(args[1], collector))
        if name == "types.array" and len(args) == 1:
            return ("array", parse_type(args[0], collector))
        if name == "core.compiler.generic":
            return ("gen", args[0].value)
    
    # Show what we actually got
    type_repr = f"{node.kind}"
    if node.kind == "name":
        type_repr = f"name({node.value})"
    elif node.kind == "call" and node.items:
        type_repr = f"call({node.items[0].value if node.items[0].kind == 'name' else '?'})"
    
    if collector:
        fail_type(node, f"Not a supported type: {type_repr}. Function parameters need types.function((inputs), output)", "E0023", collector)
    else:
        raise Exception(f"{node.file}:{getattr(node, 'start_line', 0)}: not a supported type: {type_repr}")
    return "void"

def signature(inputs, output, collector=None):
    items = inputs.items if inputs.kind == "group" else (inputs,)
    params = []
    for item in items:
        if item.kind != "param":
            if collector:
                fail_type(item, "Parameters are written 'type name'", "E0022", collector)
            else:
                raise Exception(f"{item.file}:{getattr(item, 'start_line', 0)}: parameters are written 'type name'")
        kind = item.items[0]
        if kind.kind == "call" and kind.items[0].value == "core.compiler.typeOf":
            params.append((item.value, ("typeof", parse_type(kind.items[1], collector))))
        else:
            params.append((item.value, parse_type(kind, collector)))
    return params, parse_type(output, collector)