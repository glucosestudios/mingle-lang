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
./compiler/mglc examples/hello.mgl
```

Run the resulting executable:

```bash
./examples/hello
```

The compiler generates a native executable by default.

## Features

- Statically typed language
- Native compilation through LLVM
- Functions, closures, recursion, and tuples
- Built-in standard library

## Documentation

See [`langspec.md`](langspec.md) for the language specification.

## License

See the repository for licensing information.
