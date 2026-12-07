# MbVM bytecode, version 1

A stack machine. Every instruction has the same size, and the compiler does all type checking.

## File layout

All integers are little-endian. There is no padding.

| Field | Type |
|---|---|
| magic | 4 bytes, `MGLB` |
| version | u32, `1` |
| entry | u32, index of the entry function (no arguments) |
| constant count | u32 |
| constants | see below |
| function count | u32 |
| functions | see below |

A **constant** is a u8 tag, then data. Tag `1` is a string (u32 byte length, then bytes). Tag `2` is an int (i64).

A **function** is `args` (u32), `captures` (u32), `slots` (u32), `length` (u32), then `length` instructions.

An **instruction** is 5 bytes: opcode (u8), then operand (i32). Unused operands are 0.

## Runtime model

Values are: void, bool, int (i64), string, tuple, closure (function index plus captured values), and cell (a mutable box holding one value).

Each call has a frame with its own instruction pointer, operand stack and `slots` locals. Arguments fill slots `0 .. args-1`, captures come next, and the rest start as void.

A local that a nested function uses lives in a **cell**. The closure captures the cell, so both see changes. For a function that calls itself: `NEW_CELL`, build the closure capturing that cell, then `CELL_SET`.

## Instructions

"Pops a, b" means `b` is on top.

| Op | Name | Operand | Effect |
|---|---|---|---|
| 01 | PUSH_CONST | constant | push it |
| 02 | PUSH_BOOL | 0 or 1 | push bool |
| 03 | PUSH_VOID | | push void |
| 04 | PUSH_FUNC | function | push closure with no captures |
| 05 | LOAD | slot | push slot (a cell stays a cell) |
| 06 | STORE | slot | pop into slot |
| 07 | NEW_CELL | slot | put a new void cell in slot |
| 08 | CELL_GET | | pop cell, push its value |
| 09 | POP | | discard top |
| 0A | CELL_SET | | pops value, cell (cell on top); store value |
| 0B | CLOSURE | function | pop its `captures` values (last on top), push closure |
| 10 | ADD | | pops a, b; push a+b |
| 11 | SUB | | push a-b |
| 12 | MUL | | push a*b |
| 13 | DIV | | push a/b, truncating toward zero |
| 18 | EQ | | push a==b (int, string or bool) |
| 19 | LT | | push a<b (int) |
| 1A | LE | | push a<=b (int) |
| 1B | NOT | | pop bool, push opposite |
| 20 | CONCAT | | pops a, b; push joined string |
| 21 | STR_LEN | | pop string, push byte length |
| 22 | CHAR_AT | | pops string, index; push 1-byte string, or "" if out of range |
| 23 | INT_TO_STR | | convert |
| 24 | STR_TO_INT | | convert, or trap |
| 30 | JUMP | index | go to that instruction in this function |
| 31 | JUMP_IF_FALSE | index | pop bool; jump if false |
| 40 | CALL | argc | stack: closure, arg0, arg1, ... ; pop all and enter |
| 41 | RET | | pop result, drop frame, push result to caller |
| 42 | TAILCALL | argc | like CALL, but replaces the current frame |
| 50 | WRITE | | pop string, write to stdout, push nothing |
| 51 | READ_LINE | | flush stdout; push tuple (line without newline, ok) |
| 60 | MAKE_TUPLE | count | pop values (last on top), push tuple |
| 61 | GET | index | pop tuple, push element |

Every function returns exactly one value (void counts). The program ends when the entry function returns.

## Compiler rules

- `a != b` is `EQ, NOT`. `a > b` and `a >= b` are `LE, NOT` and `LT, NOT`.
- `&&` and `||` compile to jumps. `-x` is `0 - x`.
- `std.if` with literal blocks is inlined with jumps. `return` inside such a block jumps to its end with the value on the stack.
- `std.quit()` does the same with void.
- A block stored or passed around is a normal function.

## Traps

Print a message to stderr and exit with code 1 on: division by zero, `INT64_MIN / -1`, a bad `STR_TO_INT`, a wrong value type, stack underflow, any out-of-range index, or too many frames (try 100000).

`ADD`, `SUB` and `MUL` wrap on overflow. In C++, compute in `uint64_t`, because signed overflow is undefined.

## Writing it in C++ without suffering

1. Use `std::variant` for values and `std::shared_ptr` for tuples, closures and cells. Self-capturing closures will leak; ignore that until a real garbage collector.
2. Keep frames in a `std::vector`. Never recurse in C++ for a Mingle call.
3. A `CALL` can reallocate that vector, so don't hold a reference to a frame across it.
4. Read integers byte by byte instead of casting struct pointers.
5. Build in order: loader, disassembler, then the opcodes used below. Compile with `-fsanitize=address,undefined`.

## Test file: hello world

Function 0 is `io.printLn`, function 1 is `main` (the entry).

```
constants: 0 = "\n", 1 = "Hello, World!"

fn 0 (args 1, captures 0, slots 1)
  LOAD 0
  PUSH_CONST 0
  CONCAT
  WRITE
  PUSH_VOID
  RET

fn 1 (args 0, captures 0, slots 0)
  PUSH_FUNC 0
  PUSH_CONST 1
  CALL 1
  POP
  PUSH_VOID
  RET
```

The same program as bytes:

```
4d 47 4c 42 01 00 00 00 01 00 00 00 02 00 00 00
01 01 00 00 00 0a 01 0d 00 00 00 48 65 6c 6c 6f
2c 20 57 6f 72 6c 64 21 02 00 00 00 01 00 00 00
00 00 00 00 01 00 00 00 06 00 00 00 05 00 00 00
00 01 00 00 00 00 20 00 00 00 00 50 00 00 00 00
03 00 00 00 00 41 00 00 00 00 00 00 00 00 00 00
00 00 00 00 00 00 06 00 00 00 04 00 00 00 00 01
01 00 00 00 40 01 00 00 00 09 00 00 00 00 03 00
00 00 00 41 00 00 00 00
```