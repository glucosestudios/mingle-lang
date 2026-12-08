# Mingle Language — LLM Guide

**Audience:** AI models that read, generate, refactor, or compile Mingle source (`.mgl`) and standard-library source (`.mgllib`).

**Purpose:** Single authoritative reference for the Mingle language as implemented in this repo, written from the compiler/runtime source. If this document disagrees with the source, the source wins — please update this file.

**Source of truth (all under `/home/lucas/Projects/mingle-lang/`):**
`langspec.md`, `compiler/lexer.py`, `compiler/parser.py`, `compiler/typesystem.py`, `compiler/compiler.py`, `compiler/native.py`, `compiler/loader.py`, `compiler/mglc`, `compiler/lib/*.mgllib`, `runtime/mgrt.c`, `examples/*.mgl`, `.gitignore`.

---

## 1. What Mingle is

Small, statically typed language with two execution paths:

1. **Native (LLVM)** — `python3 mglc.py file.mgl` compiles to LLVM IR (`llvmlite`), then to a native executable via `cc` + `runtime/mgrt.c`.
2. **Macro/intrinsic expansion** — stdlib is largely `core.compiler.intrinsic` / `core.compiler.macro` forms expanding to instructions at compile time.

Key facts:
- **No `if`/`else`/`while`/`for` syntax.** Control flow via `std.if`, `std.while`, recursion.
- **Statically typed**, no implicit conversions, no floats, no structs; arrays hold ints only.
- **Every value is one 64-bit word:** int, bool (0/1), void (0), or heap pointer (string/tuple/closure/cell).
- **Functions are values** and capture variables (closures).
- **Tail calls optimized** (direct return-call uses no extra stack).
- **Garbage collected** (conservative mark-and-sweep); compiles to native machine code.
- **Signed 64-bit int wrap** on overflow; division truncates toward zero; `/0` and `MIN/-1` trap.

---

## 2. The Golden Rules (read before generating code)

Enforced by the compiler; violating any produces a compile error.

| # | Rule | Example |
|---|------|---------|
| 1 | No `if`/`else`/`while`/`for` syntax. | `std.if(c,{a},{b})`, `std.while({...},{...})`, recursion. |
| 2 | `use` and `return` are calls. | `use(":/std");` and `return(x);` |
| 3 | `return(x)` leaves only the **nearest braces**, not the enclosing function. | `return` inside an `std.if` branch exits that branch only. |
| 4 | Every statement ends with `;`. | `types.int x = 1;` |
| 5 | A non-void value may not be ignored. | `add(1,2);` → error "the int value is ignored". |
| 6 | All types are prefixed. | `types.int`, never `int`. |
| 7 | Names use camelCase. | `myFunc`, `io.printLn` |
| 8 | Do not invent library functions. | Only §11 functions exist. |
| 9 | `.mgl` files may not `use(":/core")` or `use(":/core/...")`. | Only `.mgllib` files access core. |
| 10 | Top level allows only `use(...)`, `types.function name = ...`, and one entry line. | No top-level expressions. |

---

## 3. Lexical rules

Source files end in `.mgl`.

- **Comments:** `#` to end of line.
- **Names:** `[A-Za-z_]\w*`, may be dot-joined (`io.printLn`). camelCase by convention.
- **Integer literals:** decimal digits; leading `-` is unary minus. Max `< 2^63`; `-2^63` only via unary minus on a literal.
- **Strings:** double-quoted, single line. Escapes: `\n`, `\t`, `\"`, `\\` only.
- **Booleans:** `true`, `false`.
- Whitespace/comments ignored.

Parser accepts unary `!`, but `langspec.md` says "There is no `!`". Negate bool with `x == false`. Do not generate `!`.

Tokens: `COMMENT NEWLINE SPACE STRING NUMBER NAME PUNCT EOF`. Punct: `== != <= >= && || [-+*/=<>!(){}[],;.]`.

## 4. Program structure

Top level allows only:

1. `use(":/path");` imports
2. `types.function name = <value>;` declarations
3. One entry line: `types.function std.entry = main;`

```mingle
use(":/std");
use(":/io");
use(":/types");

types.function main = std.function((), types.void, {
    io.printLn("Hello, World!");
});

types.function std.entry = main;
```

- `main` is a function **value**; `main()` calls it.
- Top-level functions may be used before declared (forward references OK).
- Entry function takes **no inputs**.
- If entry RHS is a direct `std.function(...)` expression, it is compiled as an anonymous `<entry>` function.
- `types.cast` may be declared at top level in non-user (library) files only.
- `std.entry` may be declared only once in user files.

## 5. Type system

All types carry the `types.` prefix. Internal representation (`typesystem.py`):

| Source form | Internal | Meaning |
|-------------|----------|---------|
| `types.int` | `"int"` | signed 64-bit |
| `types.string` | `"string"` | immutable bytes |
| `types.bool` | `"bool"` | `true`/`false` |
| `types.void` | `"void"` | no value |
| `types.tuple(A, B, ...)` | `("tuple", (...))` | fixed-size tuple |
| `types.function((A, B), R)` | `("fn", (A, B), R)` | function type |
| `core.compiler.generic("T")` | `("gen", "T")` | type variable (stdlib only) |
| — | `"never"` | no value produced (internal) |

Type rules:
- **No floats, structs, or implicit conversions.** Arrays exist but hold only ints.
- `types.int` wraps on overflow; `types.string` immutable.
- Every declaration needs a value: `types.int count = 0;`
- `types.cast(int, types.string)` → string; `types.cast(string, types.int)` → int (runtime error if invalid/too large).
- `types.length(s)` → byte length.
- Function types written in full at declaration: `types.function((types.int), types.int) f`. Plain `types.function name = ...` infers the signature.
- A parameter can capture its own type via `core.compiler.typeOf(...)`: `(name, ("typeof", type))`.


## 6. Variables and scope

```mingle
types.int count = 0;
count = count + 1;
```

- Every declaration needs an initializer.
- **Only local variables can be assigned** (`name = expr;`); top-level names cannot be reassigned.
- A name cannot be declared twice in the same scope.
- Locals must be declared before use.
- Braces `{ ... }` create a scope.
- Nested blocks and functions see outer locals; assignments are shared (closures capture cells for mutable/recursive vars).
- A variable that is assigned inside a function, referenced by a nested function, or is recursive, becomes a **heap cell** (`NEW_CELL`/`CELL_GET`/`CELL_SET`); otherwise a plain stack slot (`LOAD`/`STORE`).

## 7. Operators and precedence

Loosest to tightest (`parser.py` `LEVELS`):

| Level | Operators | Operands | Result | Notes |
|-------|-----------|----------|--------|-------|
| 1 | `\|\|` | bool | bool | short-circuit |
| 2 | `&&` | bool | bool | short-circuit |
| 3 | `==` `!=` | int, string, bool | bool | operands same type |
| 4 | `<` `<=` `>` `>=` | int | bool | |
| 5 | `+` `-` | int; `+` also string | int or string | `+` joins strings |
| 6 | `*` `/` | int | int | `/` truncates toward zero |
| 7 | unary `-` | int | int | |

- **No `!`, `%`, `+=`, `++`.** Negate bool: `x == false`.
- `!=` = `EQ`+`NOT`; `>` = `LE`+`NOT`; `>=` = `LT`+`NOT`.
## 8. Functions

`std.function(inputs, output, body)` always takes exactly three arguments.

```mingle
types.function add = std.function((types.int a, types.int b), types.int, {
    return(a + b);
});
```

- `inputs` is a single `type name` or a group `(type name, type name, ...)`.
- A **bare block** `{ ... }` is a function with no inputs: `types.function one = { return(1); };`
- A non-void function must reach `return` on every path.
- Functions are **values**: passed, returned, capture variables (closures).
- A local function may call itself via `std.function` (gets a heap cell so the closure can refer to itself).

### Calling

- `f()` calls a function value; `std.function(...)` creates a closure.
- A call whose result is returned directly is a **tail call** (no extra stack; compiler turns `CALL`+`RET` into `TAILCALL`; native turns self tail calls into loops, others into `musttail`).
- Native limited by 256 MiB stack.
- Calling a non-function → compile error. Wrong arg count → compile error.

## 9. Control flow — most important semantics

### `return(x)` and `std.quit()`

- `return(x)` gives `x` to the **nearest braces** `{ ... }`, then skips code after it in that block.
- `std.quit()` leaves nearest braces with no value.
- Both must be whole statements; code after them in the same block is skipped.
- `return(x)` does **not** return from the enclosing function unless the nearest braces are the function body.

### `std.if`

```mingle
std.if(condition, thenBlock, elseBlock)
```

- Always three arguments. Condition is a block. Both branches are blocks.
- It is an **expression**: `types.int sign = std.if(n < 0, { return(-1); }, { return(1); });`
- Both branches must produce the **same type**. Use `{}` for an empty branch.
- `return` inside a branch leaves only that branch — do **not** use `std.if` to early-return from a function; return the value of the whole `std.if`.

**Wrong:** `std.if(done, { return(0); }, {});`  (return leaves the branch only → type error)

**Right:**
```mingle
return(std.if(done, { return(0); }, {
    return(compute());
}));
```
## 10. Tuples

```mingle
types.tuple(types.int, types.bool) r = types.tuple(5, true);
types.int value = r[0];
```

- Indexes must be **constants** (integer literals).
- Tuples return several values.
- `types.tuple(...)` is a callable constructor.
## 11. Standard library (complete)

Import with `use(":/std");`, `use(":/io");`, `use(":/types");`. Others: `use(":/math");`, `use(":/util");`, `use(":/random");`, `use(":/time");`, `use(":/raylib");`, `use(":/types/string");`.

### `std`

| Function | Signature | Result |
|----------|-----------|--------|
| `std.if` | `(bool, fn(), fn())` → `T` | chosen branch value (macro) |
| `std.while` | `(fn()→bool, fn()→void)` → void | inline loop (macro) |
| `std.quit` | `()` → void | leave nearest block (macro) |
| `return` | `(T)` → void | leave nearest block with value (macro) |
| `std.function` | `(inputs, output, body)` → function | create closure (builtin) |
| `std.entry` | function value | program entry point |

### `io`

| Function | Signature | Result |
|----------|-----------|--------|
| `io.print` | `(string)` → void | write string |
| `io.printLn` | `(string)` → void | write string + newline |
| `io.readLn` | `()` → string | read a line; `"quit"` at end of input |

### `types`

| Function | Signature | Result |
|----------|-----------|--------|
| `types.cast` | `(int, typeOf(string))` → string | int → string |
| `types.cast` | `(string, typeOf(int))` → int | string → int; runtime error if invalid/too large |
| `types.cast` | `(bool, typeOf(string))` → string | `"true"` / `"false"` |
| `types.tryCast` | `(string, typeOf(int))` → `tuple(int, bool)` | string → int as `(value, ok)`; never a runtime error |
| `types.length` | `(string)` → int | byte length |
| `types.charAt` | `(string, int)` → string | one byte as string, `""` if out of range |
| `types.slice` | `(string, int, int)` → string | substring, excluding `end` |
| `types.indexOfAny` | `(string, string, int)` → int | first match pos, or `-1`; `from` ≥ 0 |
| `types.isOneOf` | `(string, string)` → bool | char in `chars` |
| `types.isDigit` | `(string)` → bool | is a digit |
| `types.trim` | `(string)` → string | removes surrounding spaces only |
| `types.isInt` | `(string)` → bool | optional `-` then digits; no size check |

`indexOfAny`, `isOneOf`, `isDigit`, `trim`, `isInt` are recursive in `types.mgllib`.

### `types/string`

| Function | Result |
|----------|--------|
| `types.string.startsWith(s, prefix)` | bool |
| `types.string.endsWith(s, suffix)` | bool |
| `types.string.contains(s, needle)` | bool (`indexOfAny != -1`) |
| `types.string.repeat(s, n)` | string, `s` repeated `n` times (`n ≥ 0`) |
| `types.string.padLeft(s, width, pad)` | string |
| `types.string.padRight(s, width, pad)` | string |
| `types.string.replaceFirst(s, old, new)` | string, original if not found |

### `math`

`math.abs`, `math.min`, `math.max`, `math.clamp(x,lo,hi)`, `math.pow(base,exp)` (`exp≥0`, recursive), `math.gcd(a,b)`, `math.sign(x)` — all `(int...) → int`.

Graceful variants return `(value, ok)` instead of a runtime error: `math.tryDiv(a,b)`, `array.tryGet(arr,i)`, `json.tryParseInt(s)`; `array.trySet(arr,i,v)` returns a bool.

### `util`

`util.assert(cond, msg)` → void (prints on failure, no abort). `util.assertEq(a, b, msg)` → void.

### `random`

`random.seed(s)` → void. `random.int(lo, hi)` → int in `[lo, hi]`. `random.bool()` → bool.

### `time`

`time.now()` → int (Unix seconds). `time.millis()` → int (monotonic-ish ms). `time.sleep(ms)` → void.

### `raylib` (needs `-lraylib -lGL -lX11` at link)

Colors via `raylib.color(r,g,b,a)` (packed int): `white`, `black`, `red`, `green`, `blue`, `yellow`, `orange`, `purple`, `pink`, `skyblue`, `gray`, `darkgray`, `lightgray`, `brown`, `gold`.

| Function | Result |
|----------|--------|
| `raylib.initWindow(w,h,title)` / `closeWindow()` | void |
| `raylib.windowShouldClose()` | bool |
| `raylib.setTargetFPS(fps)` | void |
| `raylib.beginDrawing()` / `endDrawing()` | void |
| `raylib.clearBackground(color)` | void |
| `raylib.drawRectangle(x,y,w,h,color)` | void |
| `raylib.drawText(text,x,y,fontSize,color)` | void |
| `raylib.drawLine(x1,y1,x2,y2,color)` | void |
| `raylib.drawCircle(cx,cy,radius,color)` | void |
| `raylib.isKeyPressed(key)` / `isKeyDown(key)` | bool |

Key constants: `keyEscape=256`, `keySpace=32`, `keyEnter=257`, `keyLeft=263`, `keyRight=262`, `keyUp=265`, `keyDown=264`, `keyA=65`, `keyW=87`, `keyS=83`, `keyD=68`.

### Other libraries (import each with `use(":/name");`)

| Function | Result |
| --- | --- |
| `array.create(n)` | array of `n` zeros. Elements are ints only; at most 4,194,304 |
| `array.length(a)`, `array.get(a, i)`, `array.set(a, i, v)` | length / element / void. `a[i]` also works. Out-of-range is a runtime error |
| `os.exit(code)` | stops the whole program at once, from anywhere (`std.quit()` only leaves the nearest block) |
| `os.argCount()` | number of command-line arguments (the program name is not counted) |
| `os.arg(i)` | `(string, bool)`: argument `i` counting from 0 |
| `os.env(name)` | `(string, bool)`: environment variable, `ok` false if unset |
| `fs.read(path)` | `(string, bool)`: whole file, binary safe, up to 64 MB |
| `fs.write(path, data)`, `fs.append(path, data)` | bool: whether it worked |
| `fs.exists(path)`, `fs.remove(path)` | bool |
| `net.connect(host, port)` | socket handle, or `-1`. IPv4 and IPv6 |
| `net.listen(port)` | server socket, or `-1`. Accepts IPv6 and IPv4 clients where IPv6 exists |
| `net.accept(server)` | client socket, or `-1` |
| `net.send(sock, data)` | bytes sent, or `-1` |
| `net.recv(sock, max)` | up to `max` bytes. `""` at end of stream, on error or after a timeout |
| `net.setTimeout(sock, ms)` | bool: limit how long `recv`/`send` may block (0 = no limit) |
| `net.close(sock)` | void |
| `crypto.sha256(s)`, `crypto.md5(s)` | lowercase hex string |
| `crypto.randomBytes(n)` | string of `n` random bytes (`""` if `n <= 0`) |
| `json.stringifyInt/Bool/String/Null`, `json.parseInt/Bool/Null` | JSON text for a value / value from JSON text |
| `util.assert(cond, msg)`, `util.assertEq(a, b, msg)` | print `assert failed: ...` and exit with code 1 when false |
| `raylib.mouseX()`, `raylib.mouseY()` | mouse position in pixels |
| `raylib.isMouseDown(b)`, `raylib.isMousePressed(b)` | bool. Buttons: `raylib.mouseLeft()`, `mouseRight()`, `mouseMiddle()` |

### `thread` (Native Concurrency)
Import with `use(":/thread");`. Provides safe OS-level threading integrated with the garbage collector.

| Function | Signature | Result |
|----------|-----------|--------|
| `thread.spawn` | `(types.function((), types.int))` → `types.threadHandle` | Spawns a worker thread. |
| `thread.join` | `(types.threadHandle)` → `types.int` | Blocks and returns the worker's result. |
| `thread.detach` | `(types.threadHandle)` → `types.void` | Detaches the thread; cleans up on exit. |
| `thread.mutexCreate` | `()` → `types.mutex` | Creates a new mutex. |
| `thread.mutexLock` | `(types.mutex)` → `types.void` | Locks the mutex. |
| `thread.mutexUnlock` | `(types.mutex)` → `types.void` | Unlocks the mutex. |
| `thread.mutexDestroy`| `(types.mutex)` → `types.void` | Destroys the mutex. |

Not available yet: floats, structs, arrays of anything but ints, TLS/HTTPS, threads and multi-client servers.

## 12. Modules, imports, and `core`

### `use(":/x/y");`

- Loads `lib/x/y.mgllib` relative to the compiler's `lib` directory.
- Each file loads once; circular imports are allowed and harmless.
- Only `.mgllib` files may `use(":/core")` or `use(":/core/...")`. `.mgl` user files are rejected.

### `core.compiler` (native to the compiler; `.mgllib` only)

Metaprogramming primitives used to write the stdlib:

| Primitive | Meaning |
|-----------|---------|
| `core.compiler.type(name)` | declare a primitive type |
| `core.compiler.generic("T")` | type variable filled in at each use |
| `core.compiler.typeOf(type)` | param receives a type itself; emits nothing |
| `core.compiler.builtin("name")` | something Mingle cannot express yet |
| `core.compiler.intrinsic(inputs, output, body)` | args pushed, then body's `emit`s replace the call |
| `core.compiler.macro(inputs, output, body)` | args are unevaluated code, placed only by `splice` |
| `core.compiler.operator(symbol, f)` | add an operator overload |
| `core.compiler.emit(op, operand)` | output one instruction |
| `core.compiler.splice(code)` | compile an argument here (block inlined; stored function loaded+called) |
| `core.compiler.label(name)` | mark a position (fresh per expansion) |
| `core.compiler.jump(name)` / `jumpIfFalse(name)` | control flow within a macro |
| `core.compiler.exitBlock()` | leave the caller's nearest block with value on top |

## 13. Toolchain

### Compiler CLI (`compiler/mglc`)

```
./compiler/mglc program.mgl                 # native executable by default
./compiler/mglc program.mgl --native -o program   # native executable
./compiler/mglc program.mgl --native -O0 -o program   # opt level 0-3 (default 3)
./compiler/mglc program.mgl --native --emit-llvm ir.ll  # keep optimised IR
./compiler/mglc program.mgl -o custom.out   # custom output name
```

- Default output: `program` (strips `.mgl`).
- Requires `llvmlite` and `cc` for native.
- Links against `runtime/mgrt.c`, `runtime/raylib_wrap.c`, `runtime/extra_wrap.c`, `-lraylib -lm -ldl -lpthread -lGL -lX11`.
- `MINGLE_GC_STATS=1 ./program` prints GC statistics on exit (native only).

### Error messages

- Compile errors: `file:line:column: message`; name file and line.
- Native runtime errors: `mingle: ...` then `_exit(1)`.


## 15. Memory model and garbage collection (native back end)

From `runtime/mgrt.c`:

- Every Mingle value is one 64-bit word: int, bool (0/1), void (0), or a pointer to a heap object.
- Heap objects: strings, tuples, closures, cells. Strings are NUL-terminated (`MgString` with `length` + `data[]`).
- Memory: conservative **mark-and-sweep collector**. Scans the machine stack, registers, and every live object for words pointing into allocated objects. Compiled code needs no GC bookkeeping.
- **Cycles (self-referencing local functions) are collected** by the conservative mark-and-sweep GC.
- Small objects live in 64 KiB blocks (size classes 32–4096); large objects are `malloc`'d and kept in a sorted array.
- GC threshold defaults to 32 MiB (`bytes_since_gc`).
- Stack overflow: compiled code checks `llvm.frameaddress` against `mg_stack_limit` on functions that call; traps `"call stack overflow"`.
- Division traps: `"division by zero"`, `"division overflow"`.


## 16. Code generation guidelines for LLMs

### Do
- Use `types.int`, `types.string`, `types.bool`, `types.void`, `types.tuple(...)`, `types.function((...), ...)` everywhere.
- End every statement with `;`.
- Use `std.if(cond, {a}, {b})` for conditionals; `std.while({cond}, {body})` for loops.
- Use `return(x)` to produce a value from the nearest block.
- Make the entry point: `types.function std.entry = main;`
- Prefix library calls: `io.printLn(...)`, `types.cast(...)`, `math.abs(...)`.
- Use tail recursion (return the call directly) when `std.while` is awkward.
- Index tuples only with constant literals: `r[0]`.
- Declare variables before use; one declaration per name per scope.
- Write full function types at top level: `types.function((types.int), types.int) f`.

### Don't
- Do **not** write `if`, `else`, `while`, `for` as syntax.
- Do **not** write bare `int`, `string`, `bool` without `types.`.
- Do **not** ignore a non-void value (`foo();` when `foo` returns int → error).
- Do **not** use `return` inside `std.if` to exit the enclosing function (it only exits the branch).
- Do **not** use `break` (doesn't exist).
- Do **not** use `!`, `%`, `+=`, `++`.
- Do **not** invent library functions not in §11.
- Do **not** `use(":/core")` from a `.mgl` file.
- Do **not** declare `std.entry` more than once.
- Do **not** declare a top-level value that isn't `std.function(...)` (except `types.cast` in libs).
- Do **not** index a tuple with a non-constant or out-of-range index.

### Common patterns

**Integer-to-string:**
```mingle
types.int n = 42;
types.string s = types.cast(n, types.string);
```

**String-to-int with validation:**
```mingle
types.string s = "42";
types.int n = types.cast(s, types.int);  # runtime error if not a valid int
```

**Multiple return values via tuple:**
```mingle
types.tuple(types.int, types.int) r = types.tuple(1, 2);
types.int a = r[0];
types.int b = r[1];
```

**Early exit from a block:**
```mingle
types.int x = std.if(cond, { return(1); }, { return(2); });
```

**Reading input until "quit":**
```mingle
types.string line = types.trim(io.readLn());
std.if(line == "quit", {}, { io.printLn(line); repl(); });
```


## 17. Known limitations and gotchas

1. **`return` leaves nearest braces, not function.** This is the #1 source of bugs. See §9.
2. **`std.if` is an expression; both branches must unify.** An empty branch `{}` produces void — only use it where void is expected, or structure so both branches produce the same type.
3. **Non-void values cannot be ignored.** `someFuncReturningInt();` is an error. Wrap in `std.if` or assign to a variable, or call a void function.
4. **No `break`, no `!`, no `%`, no `+=`.**
5. **No floats or structs; arrays are int-only.** All numbers are `types.int`.
7. **Integer division truncates toward zero; `/0` and `MIN/-1` trap.**
8. **String escapes limited to `\n \t \" \\`.** No `\r`, `\x`, unicode escapes.
9. **Strings are single-line in source** (lexer regex `[^\"\\\\\\n]*`).
10. **`io.readLn()` returns `"quit"` at end of input** (not an empty string or error).
11. **`:/current`, `core.vm.fetch`, software interrupts, arrays are design ideas, not implemented** (`langspec.md` "Known limits").
13. **The standard library's `indexOfAny`, `trim`, `isInt`, etc. are recursive** — deep strings can hit frame limits.
14. **`types.cast(string, types.int)` does not check size** (`types.isInt` also doesn't check size); overflow → runtime error.


## 18. Complete minimal example

`examples/01_hello.mgl`:
```mingle
use(":/std");
use(":/io");
use(":/types");

types.function main = std.function((), types.void, {
    io.printLn("Hello, World!");
});

types.function std.entry = main;
```

Compile and run:
```bash
./compiler/mglc examples/01_hello.mgl
./examples/01_hello
```

### Example: function + std.if + tuple

```mingle
use(":/std");
use(":/io");
use(":/types");

types.function add = std.function((types.int a, types.int b), types.int, {
    return(a + b);
});

types.function main = std.function((), types.void, {
    types.int sum = add(2, 3);
    types.bool ok = sum == 5;
    std.if(ok, { io.printLn("ok"); }, { io.printLn("broken"); });
    types.tuple(types.int, types.bool) r = types.tuple(7, true);
    io.printLn(types.cast(r[0], types.string));
});

types.function std.entry = main;
```


## 19. Grammar summary (from `parser.py`)

```
program      → statement*
statement    → expression ";"
             | type name "=" expression ";"
             | name "=" expression ";"
expression   → binary (precedence levels: ||, &&, == !=, < <= > >=, + -, * /)
unary        → "-" unary | "!" unary | primary
primary      → INT | STRING | NAME(dotted)
             | "(" items ")"          # group or param list
             | "{" statement* "}"     # block
call         → primary "(" items ")" | primary "[" expression "]"
items        → expression ("," expression)*   # 'type name' pairs become param nodes
type         → name                      # types.int etc.
             | call                      # types.tuple(...), types.function(...), core.compiler.generic(...)
```

Parser node kinds: `int`, `str`, `name`, `call`, `index`, `group`, `block`, `binary`, `unary`, `decl`, `assign`, `expr`, `param`.

## 20. Files to consult when in doubt

| File | What it tells you |
|------|-------------------|
| `compiler/parser.py` | Exact syntax, precedence, node kinds, escapes |
| `compiler/typesystem.py` | Type representation, unification, `parse_type`, `signature` |
| `compiler/compiler.py` | Type checking rules, scoping, cells, tail-call detection, instruction emission |
| `compiler/native.py` | Bytecode→LLVM mapping, stack effects per instruction, runtime declarations |
| `compiler/loader.py` | `use()` resolution, top-level restrictions, operator registration |
| `compiler/lib/types.mgllib` | All operator overloads, `true`/`false`, `types.cast`, `types.length`, etc. |
| `compiler/lib/std.mgllib` | `std.if`, `std.while`, `std.quit`, `return` macro definitions |
| `compiler/lib/io.mgllib` | `io.print`, `io.printLn`, `io.readLn` |
| `runtime/mgrt.c` | GC, traps, object layout, stack limit |
| `langspec.md` | Short-form spec (the "Read this first" rules) |
| `examples/*.mgl` | Working programs for each feature |

---

**End of LLM Guide.** Keep this file in sync with the source: if you change `parser.py`, `compiler.py`, `typesystem.py`, `native.py`, or `langspec.md`, review and update the corresponding section here.

