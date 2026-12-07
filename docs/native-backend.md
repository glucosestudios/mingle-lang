# Native back end: design notes

## Why Mingle was slow (measured on `mbvm`)

| Cause | Where | Effect |
| --- | --- | --- |
| `std.while` was a recursive `std.function` taking two closures | `lib/std.mgllib` | every iteration: 2 closure calls, 2+ frames, tail call |
| `isOneOf`, `trim`, `isInt` declared self-referencing *local* functions | `lib/types.mgllib` | every call allocated a heap cell plus a closure, and leaked them (shared_ptr cycle). `isDigit` goes through `isOneOf`, which is why predicates were the worst case |
| `types.slice` was recursive concatenation | `lib/types.mgllib` | O(n^2) time and one frame per character |
| `Value = std::variant<..., std::string, shared_ptr...>` | `mbvm.cpp` | `LOAD` copied strings, every push/pop moved a 40-byte variant, atomic refcounts |
| two `std::vector`s allocated per call frame | `mbvm.cpp` | ~9 million heap allocations for a 3 million iteration loop |

## What changed

Front end / libraries (benefit both back ends)
* `std.while` is now a macro that splices condition and body inline (two jumps per iteration).
* `isOneOf`, `trim`, `isInt` use plain top-level helpers (`core.types.*`, not reachable from `.mgl`).
* `types.slice` is the new `STR_SLICE` instruction; string `==`/`!=` use the new `STR_EQ` instruction.
* Bytecode version is now 2.

Native back end (`compiler/native.py`, `runtime/mgrt.c`)
* Bytecode -> LLVM IR -> optimised object -> linked with the C runtime. The type checker and
  macro system are untouched, so syntax, static types and semantics are the same language.
* Every value is one `i64`; locals and operand-stack slots are allocas that LLVM promotes to registers.
* Known callees (`PUSH_FUNC ... CALL`) become direct calls and get inlined. A self tail call becomes
  a loop; other tail calls are `musttail` (guaranteed, all functions share one signature).
* Variables no closure captures are kept in registers instead of heap cells.
* Runtime: size-class block allocator with a conservative mark-and-sweep collector (collects cycles),
  shared one-byte strings so `charAt` never allocates, checked arithmetic traps matching `mbvm`.

## Testing

`python3 tests/run_tests.py` compiles every program in `tests/programs` and `examples` for both back
ends and compares stdout, exit code and error text. All 23 programs also match the original, unmodified
compiler + `mbvm`.

## Known differences and limits

* Linux/POSIX only for now (`mmap`, `ucontext`); tested on x86-64.
* Call depth is bounded by a 256 MiB stack, not 100000 frames.
* The collector is conservative: a stale integer that looks like a pointer can keep an object alive.
  Pointers one past the end of an object are not recognised.
* Single-threaded; stdout is buffered and flushed on exit, on `readLn` and on errors.

## Next steps worth considering

* Carry types into the IR (native `i1`/`i64`/pointer values, unboxed tuples via scalar replacement).
* Lower the standard library to IR intrinsics so `charAt`/`length` chains optimise across calls.
* A real string representation (small-string optimisation or ropes) for concatenation-heavy code.
* Precise GC with stack maps if conservativeness becomes a problem.
