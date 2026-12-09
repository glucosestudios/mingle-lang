from diagnostics import Collector, DiagnosticError, Label, Span, Suggestion, suggest
from parser import span_of, aux_span

ERROR = "<error>"          # type of an expression that already produced an error (stops cascades)

BASE_TYPES = ("int", "string", "bool", "void", "array", "float", "threadHandle", "mutex")
BASE_NAMES = ["types." + t for t in BASE_TYPES]
BARE = {"int", "string", "bool", "void", "float", "array", "tuple", "function", "str", "boolean", "integer",
        "double", "char", "long", "number", "any", "object", "list", "vec", "Int", "String", "Bool", "Float"}
BARE_FIX = {"str": "string", "boolean": "bool", "integer": "int", "double": "float", "long": "int",
            "number": "int", "Int": "int", "String": "string", "Bool": "bool", "Float": "float",
            "list": "array", "vec": "array"}


def show(t):
    if t is None:
        return "?"
    if t == ERROR:
        return "<error>"
    if isinstance(t, str):
        return t
    if t[0] == "tuple":
        return f"tuple({', '.join(map(show, t[1]))})"
    if t[0] == "fn":
        out = "?" if t[2] is None else show(t[2])
        return f"function(({', '.join(map(show, t[1]))}), {out})"
    if t[0] == "array":
        return f"array({show(t[1])})"
    return str(t[1])


def subst(t, generics, default="int"):
    """Replace bound generics in `t`. Unbound generics become `default` (arrays hold ints)."""
    if isinstance(t, str) or t is None:
        return t
    if t[0] == "gen":
        return generics.get(t[1], default) if default is not None or t[1] in generics else t
    if t[0] == "array":
        return ("array", subst(t[1], generics, default))
    if t[0] == "tuple":
        return ("tuple", tuple(subst(x, generics, default) for x in t[1]))
    if t[0] == "fn":
        return ("fn", tuple(subst(x, generics, default) for x in t[1]), subst(t[2], generics, default))
    return t


def has_generic(t):
    if isinstance(t, str) or t is None:
        return False
    if t[0] == "gen":
        return True
    if t[0] == "array":
        return has_generic(t[1])
    if t[0] == "tuple":
        return any(has_generic(x) for x in t[1])
    if t[0] == "fn":
        return any(has_generic(x) for x in t[1]) or has_generic(t[2])
    return False


def unify(want, got, generics):
    """Does `got` fit where `want` is expected? Returns the combined type, or None."""
    if want == ERROR:
        return got
    if got == ERROR:
        return want if want is not None else ERROR
    if want is None or got == "never":
        return got if want is None else want
    if isinstance(want, tuple) and want[0] == "gen":
        if want[1] not in generics:
            generics[want[1]] = got
            return got
        return unify(generics[want[1]], got, generics)
    if isinstance(got, tuple) and got[0] == "gen":        # an unresolved generic fits anything
        return want
    if isinstance(want, str) or isinstance(got, str):
        return got if want == got else None
    if want[0] != got[0]:
        return None
    if want[0] == "array":
        inner = unify(want[1], got[1], generics)
        return None if inner is None else ("array", inner)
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
    collector.add(code, msg=message, span=span_of(node), **kwargs)
    raise DiagnosticError(collector.diags)


def _type_error(collector, node, msg, label, help=None, suggestion=None, notes=None):
    collector.add("E0023", msg=msg, span=span_of(node), label=label, help=help, suggestion=suggestion, notes=notes)
    raise DiagnosticError(collector.diags)


def describe_node(node):
    return {"int": "a number", "float": "a number", "str": "a string literal", "call": "a function call",
            "binary": "an expression", "unary": "an expression", "block": "a block", "group": "a group",
            "index": "an index expression", "name": "a name"}.get(node.kind, "an expression")


def parse_type(node, collector=None):
    collector = collector or Collector()
    if node.kind == "name":
        name = node.value
        if name in BASE_NAMES:
            return name[6:]
        if name in ("types.tuple", "types.function"):
            need = ("types.tuple(types.int, types.string)" if name == "types.tuple"
                    else "types.function((types.int a), types.int)")
            _type_error(collector, node, f"`{name}` needs details to be a type", "incomplete type",
                        help=f"write the full type, for example `{need}`")
        if name in BARE:
            fixed = BARE_FIX.get(name, name)
            span = span_of(node)
            _type_error(collector, node, f"`{name}` is not a type", "not a type",
                        help=f"all Mingle types are prefixed with `types.`: write `types.{fixed}`",
                        suggestion=Suggestion(span, f"types.{fixed}", f"use `types.{fixed}`"))
        guess = suggest(name, BASE_NAMES)
        if guess:
            _type_error(collector, node, f"unknown type `{name}`", "not a known type",
                        help=f"did you mean `{guess}`?",
                        suggestion=Suggestion(span_of(node), guess, f"use `{guess}`"))
        _type_error(collector, node, f"unknown type `{name}`", "not a known type",
                    help="the types are " + ", ".join(f"`{n}`" for n in BASE_NAMES[:6]) +
                         ", `types.tuple(...)`, `types.array(...)` and `types.function(...)`")
    elif node.kind == "call" and node.items[0].kind == "name":
        name, args = node.items[0].value, node.items[1:]
        if name == "types.tuple":
            return ("tuple", tuple(parse_type(a, collector) for a in args))
        if name == "types.function":
            if len(args) != 2:
                _type_error(collector, node, f"`types.function` takes 2 inputs but {len(args)} were given",
                            "expected `types.function((inputs), output)`",
                            help="write the input types in parentheses, then the output type: "
                                 "`types.function((types.int a, types.int b), types.bool)`")
            inputs = args[0].items if args[0].kind == "group" else (args[0],)
            params = tuple(parse_type(i.items[0] if i.kind == "param" else i, collector) for i in inputs)
            return ("fn", params, parse_type(args[1], collector))
        if name == "types.array":
            if len(args) != 1:
                _type_error(collector, node, f"`types.array` takes 1 input but {len(args)} were given",
                            "expected the element type", help="write `types.array(types.int)`")
            return ("array", parse_type(args[0], collector))
        if name == "core.compiler.generic":
            return ("gen", args[0].value)
        if name in BASE_NAMES:
            _type_error(collector, node, f"`{name}` is a type, not a function", "cannot be called",
                        help=f"remove the parentheses: `{name}`")
        _type_error(collector, node, f"expected a type, found a call to `{name}`", "this is a function call, not a type",
                    help="a type looks like `types.int` or `types.tuple(types.int, types.string)`")
    _type_error(collector, node, f"expected a type, found {describe_node(node)}", "not a type",
                help="a type looks like `types.int`, `types.string` or `types.tuple(types.int, types.bool)`")


def signature(inputs, output, collector=None):
    collector = collector or Collector()
    items = inputs.items if inputs.kind == "group" else (inputs,)
    params, seen = [], {}
    for item in items:
        if item.kind != "param":
            probe = Collector()
            try:
                parse_type(item, probe)
                is_type = True
            except DiagnosticError:
                is_type = False
            src = collector.text_of(span_of(item)) or "type"
            if is_type:
                collector.add("E0001", msg="this parameter has a type but no name", span=span_of(item),
                              label="expected a name after the type",
                              help=f"write `{src} name`, for example `{src} value`",
                              suggestion=Suggestion(Span(item.file, item.end_line, item.end_col, item.end_line,
                                                         item.end_col), " value", "name the parameter"))
            else:
                name = src if item.kind == "name" else "x"
                collector.add("E0001", msg="this parameter has a name but no type", span=span_of(item),
                              label="parameters are written `type name`",
                              help=f"write the type first, for example `types.int {name}`",
                              suggestion=Suggestion(span_of(item), f"types.int {name}", "give the parameter a type")
                              if item.kind == "name" else None)
            raise DiagnosticError(collector.diags)
        name = item.value
        if name in seen:
            collector.add("E0009", msg=f"the parameter `{name}` is declared twice", span=aux_span(item),
                          label="declared again here",
                          labels=[Label(aux_span(seen[name]), "first declared here")],
                          help="give each parameter its own name")
            raise DiagnosticError(collector.diags)
        seen[name] = item
        kind = item.items[0]
        if kind.kind == "call" and kind.items[0].kind == "name" and kind.items[0].value == "core.compiler.typeOf":
            params.append((name, ("typeof", parse_type(kind.items[1], collector))))
        else:
            params.append((name, parse_type(kind, collector)))
    return params, parse_type(output, collector)