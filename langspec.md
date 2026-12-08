# Mingle language specification

For AI models reading or writing Mingle. Describes the current `mglc` and the native back end

## Read this first

Mingle is a small, statically typed language. It is not C, Rust or JavaScript. When generating code, follow these rules.

- There is no `if`, `else`, `while` or `for` syntax. Use `std.if`, `std.while` or recursion.
- `use` and `return` are written as calls: `use(":/std");` and `return(x);`.
- `return(x)` leaves only the **nearest braces**, not the enclosing function.
- Every statement ends with `;`.
- A non-void value may not be ignored.
- All types are prefixed: `types.int`, never `int`.
- Names use camelCase.
- Do not invent library functions. Only those listed below exist.

## Program structure

Source files end in `.mgl`. The top level allows only `use(...)`, function declarations of the form `types.function name = std.function(...);`, and one entry line. The entry function takes no inputs.

```
use(":/std");
use(":/io");
use(":/types");

types.function main = std.function((), types.void, {
    io.printLn("Hello, World!");
});

types.function std.entry = main;
```

`main` is the function as a value. `main()` calls it. Top-level functions may be used before they are declared.

## Lexical rules

- Comments run from `#` to the end of the line.
- Names match `[A-Za-z_]\w*` and may be joined with dots.
- Integer literals are decimal. A leading `-` makes them negative.
- Strings use double quotes, on one line. Escapes: `\n`, `\t`, `\"`, `\\`.
- Booleans are `true` and `false`.

## Types

| Type | Meaning |
| --- | --- |
| `types.int` | signed 64-bit; `+ - *` wrap on overflow |
| `types.string` | immutable bytes |
| `types.bool` | `true` or `false` |
| `types.void` | no value |
| `types.tuple(A, B, ...)` | fixed group of values |
| `types.function((A, B), R)` | function taking A and B, returning R |

There are no floats, structs or implicit conversions. Arrays exist but hold only ints (see the library table below).

Plain `types.function name = ...` infers the signature in a declaration. Inputs must use the full form, for example `types.function((types.int), types.int) f`.

## Variables and scope

```
types.int count = 0;
count = count + 1;
```

Every declaration needs a value. Only local variables can be assigned. Braces create a scope, and a name cannot be declared twice in the same one. Locals must be declared before use. Nested blocks and functions see outer locals, and assignments are shared with them.

## Operators

From loosest to tightest binding:

| Operators | Operands | Result |
| --- | --- | --- |
| `\|\|` | bool | bool, short-circuit |
| `&&` | bool | bool, short-circuit |
| `==` `!=` | two int, string or bool | bool |
| `<` `<=` `>` `>=` | int | bool |
| `+` `-` | int; `+` also joins strings | int or string |
| `*` `/` | int | int; `/` truncates toward zero |
| unary `-` | int | int |

There is no `!`, `%`, `+=` or `++`. To negate a bool, write `x == false`.

## Functions

`std.function(inputs, output, body)` always takes three arguments.

```
types.function add = std.function((types.int a, types.int b), types.int, {
    return(a + b);
});
```

A non-void function must reach `return` on every path. A bare block `{ ... }` is a function with no inputs:

```
types.function one = { return(1); };
```

Functions are values: they can be passed, returned and capture variables. A local function may call itself when declared with `std.function`.

## Blocks, return and quit

`return(x)` gives `x` to the nearest braces. `std.quit()` leaves the nearest braces with no value. Both must be whole statements. Code after them in the same block is skipped.

`std.if(condition, thenBlock, elseBlock)` always takes three arguments. Use `{}` for an empty branch. It is an expression, and both branches must give the same type.

```
types.int sign = std.if(n < 0, { return(-1); }, { return(1); });
```

**Common mistake.** This does not leave the function early:

```
# WRONG: the return only leaves the if branch, giving a type error
std.if(done, { return(0); }, {});
```

Return the value of the whole `std.if` instead:

```
return(std.if(done, { return(0); }, {
    return(compute());
}));
```

Likewise, `std.quit()` inside an `std.if` branch leaves only that branch. The statements after the `std.if` still run.

## Loops

```
types.int i = 0;
std.while({ return(i < 3); }, {
    i = i + 1;
});
```

The condition is a block so it can be checked again. The body gives no value. There is no `break`; make the condition false and guard the remaining work with `std.if`.

Recursion also works. A call whose result is returned directly is a tail call and uses no extra stack. The VM allows 100000 frames.

## Tuples

```
types.tuple(types.int, types.bool) r = types.tuple(5, true);
types.int value = r[0];
```

Indexes must be constants. Tuples are the way to return several values.

## Standard library

Import with `use(":/std");`, `use(":/io");` and `use(":/types");`.

| Function | Result |
| --- | --- |
| `std.if(c, a, b)` | value of the chosen branch |
| `std.while(condition, body)` | void |
| `std.quit()` | leaves the nearest block |
| `io.print(s)` | void |
| `io.printLn(s)` | void, adds a newline |
| `io.readLn()` | string; `"quit"` at end of input |
| `types.cast(intValue, types.string)` | string |
| `types.cast(text, types.int)` | int; runtime error if invalid or too large |
| `types.cast(boolValue, types.string)` | `"true"` or `"false"` |
| `types.tryCast(text, types.int)` | `(value, ok)` tuple; `ok` is false (and `value` 0) if invalid or too large, no runtime error |
| `types.length(s)` | length in bytes |
| `types.charAt(s, i)` | one byte as a string, or `""` if out of range |
| `types.slice(s, start, end)` | substring, excluding `end` |
| `types.indexOfAny(s, chars, from)` | first match position, or `-1`; `from` must be 0 or more |
| `types.isOneOf(c, chars)` | whether one character is in `chars` |
| `types.isDigit(c)` | whether it is a digit |
| `types.trim(s)` | removes surrounding spaces only |
| `types.isInt(s)` | optional `-` then digits; does not check size |

## Libraries and core

`use(":/x/y");` loads `lib/x/y.mgllib`. Each file loads once, and circular imports are allowed. Only `.mgllib` files may use `:/core`.

`core.compiler` is known natively by the compiler:

- `intrinsic` pushes arguments, then emits listed instructions.
- `macro` receives unevaluated code and places it with `splice`.
- `emit`, `label`, `jump`, `jumpIfFalse` and `exitBlock` generate code.
- `operator`, `type`, `generic`, `typeOf` and `builtin` declare language pieces.

`core.vm` provides `write`, `readLine`, `length` and `charAt`. Grammar and precedence are currently fixed in `parser.py`.

## Toolchain

```
python3 mglc.py program.mgl          # native executable by default
python3 mglc.py program.mgl -d       # also prints disassembly

python3 mglc.py program.mgl --native -o program   # native executable (LLVM, needs llvmlite and cc)
./program
```

Native options: `-O0` to `-O3` (default 3) and `--emit-llvm FILE` to keep the optimised IR. The native
program behaves like the VM except: runtime errors start with `mingle:`; the call depth is limited by a
256 MiB stack instead of 100000 frames; and the optimiser may turn non-tail recursion that only
accumulates a value into a loop. Memory is garbage collected, so self-referencing local functions do not leak.
`MINGLE_GC_STATS=1 ./program` prints collector statistics on exit.

Compile errors name the file and line. Runtime errors start with `mingle:` and exit with code 1.

## Known limits

- Self-referencing local functions are collected by the GC (no leaks).
- `:/current`, `core.vm.fetch` and software interrupts are design ideas that are not implemented.
- No floats, structs, arrays of non-ints, TLS/HTTPS, threads or multi-client servers.

## Graceful error handling

Mingle has no exceptions. Operations that can fail at run time have a `try` twin that
returns a `(value, ok)` tuple (or just a bool) instead of stopping the program, the same
convention as `io.readLineRaw`:

| Function | Result |
| --- | --- |
| `types.tryCast(text, types.int)` | `(int, bool)` |
| `json.tryParseInt(text)` | `(int, bool)` |
| `array.tryGet(arr, i)` | `(int, bool)`; `ok` is false if `i` is out of range |
| `array.trySet(arr, i, v)` | bool: whether the write happened |
| `math.tryDiv(a, b)` | `(int, bool)`; `ok` is false for a zero divisor or `minInt / -1` |

```
types.tuple(types.int, types.bool) r = types.tryCast(input, types.int);
std.if(r[1], { io.printLn("got " + types.cast(r[0], types.string)); }, { io.printLn("not a number"); });
```

The plain versions (`types.cast`, `arr[i]`, `/`) still stop the program with a `mingle:` error.
Networking never stops the program: `net.*` calls give `-1` on failure and `net.recv` gives `""`.

## More libraries

Import each with `use(":/name");`.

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

Not available yet: floats, structs, arrays of anything but ints, TLS/HTTPS, threads and multi-client servers.
