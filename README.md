# Mingle

Mingle is a small, statically typed programming language designed for simplicity and performance. It features a custom compiler and native compilation through LLVM.

## Getting Started

Clone the repository:

```bash
git clone https://github.com/glucosestudios/mingle-lang.git
cd mingle-lang
```

Compile a Mingle source file:

```bash
./compiler/mglc examples/01_hello.mgl
```

Run the resulting executable:

```bash
./examples/01_hello
```

The compiler generates a native executable by default.

## Features

- Statically typed language
- Native compilation through LLVM
- Functions, closures, recursion, and tuples
- Built-in standard library: files, command-line arguments, TCP networking, crypto hashes, JSON, arrays, raylib graphics (keyboard and mouse)
- `(value, ok)` variants of the calls that can fail, so programs can handle errors without crashing

## Documentation

See [`langspec.md`](langspec.md) for the language specification.

## License

`mingle-lang` is coded with assistance from LLM tools.
See the repository for licensing information.
