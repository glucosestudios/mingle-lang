# Mingle Web Framework Design

## 1. Architecture
The Mingle web framework is designed to be purely functional, zero-allocation (after setup), and highly performant, leveraging Mingle's native LLVM compilation.

### Core Principles
- **No Mutable State**: The router is a composed function, not a mutable registry. This avoids the need for generic arrays or global state, which are limited in Mingle, and eliminates lock contention.
- **Tuple-based Data**: Requests and Responses are represented as typed tuples, which are natively supported and efficiently handled by the compiler without heap allocation for the structure itself.
- **Functional Routing**: Routes are added by wrapping the previous router function. This creates a highly optimized chain of `std.if` checks that LLVM can easily inline and optimize into a branch sequence.

## 2. Public API
- `web.createApp()`: Returns a default "not found" router function.
- `web.get(router, path, handler)`: Returns a new router function that handles `GET` requests to `path`.
- `web.post(router, path, handler)`: Returns a new router function that handles `POST` requests to `path`.
- `web.listen(router, port)`: Starts the HTTP server.
- `web.textResponse`, `web.jsonResponse`, `web.htmlResponse`, `web.redirectResponse`: Response helpers.

## 3. Request & Response Representation
Since Mingle lacks structs, we use typed tuples:
- **Request**: `types.tuple(types.string, types.string, types.string, types.string)` representing `(method, path, query, body)`.
- **Response**: `types.tuple(types.int, types.string, types.string)` representing `(status, headers, body)`.

Accessor functions (`web.method`, `web.path`, etc.) are provided for clean, readable syntax.

## 4. HTTP Parser Design
The parser is a simple, allocation-free string scanner:
1. Finds the first `\n` to isolate the request line.
2. Splits by spaces to extract `method` and `fullPath`.
3. Checks for `?` in `fullPath` to separate `path` and `query`.
4. Returns the tuple.

## 5. Event Loop & Concurrency
- **Stage 2 (Current)**: Uses a blocking `net.accept` and `net.recv` loop with a 5-second timeout. This is sufficient for basic functionality and single-client testing.
- **Stage 4 (Future)**: Will be upgraded to a non-blocking, `net.waitReadable` poll-based event loop to handle multiple simultaneous clients without threads, as mandated by Mingle's single-threaded runtime.

## 6. Error Handling
- Invalid requests default to a safe `GET /` fallback.
- Network errors (e.g., `net.listen` returning `-1`) trigger a clean `os.exit(1)`.
- No exceptions; all fallible operations use Mingle's standard `std.if` checks.
- All non-void return values from network calls are explicitly captured to satisfy the compiler.

## 7. Intentionally Excluded (for now)
- Complex templating engines (simple string concatenation is preferred and faster).
- Threaded concurrency (Mingle is single-threaded; async polling will be used instead).
- Deeply nested middleware chains (function composition handles this elegantly without overhead).