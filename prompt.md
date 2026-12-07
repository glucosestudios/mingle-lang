I want to significantly improve Mingle's performance and evolve it into a natively compiled programming language.

Our recent cross-language benchmarks revealed some serious performance issues:
- Arithmetic, branching, function calls, strings, and tuples are generally slower than Python.
- Type conversions are comparatively competitive.
- Tail recursion is already surprisingly efficient.
- Predicates and boolean logic are catastrophically slow, taking approximately 42.7 seconds compared to Python's 0.087 seconds.

I want you to investigate and address these performance issues, particularly the predicate/conditional execution bottleneck.

Additionally, I want to evolve Mingle into a native language, preferably using LLVM or another suitable compiler backend.

Preserve Mingle's existing language design, syntax, static type system, and semantics wherever possible. I don't want a completely different language.

You have freedom to investigate the architecture, research suitable approaches, identify weaknesses, and propose the best implementation strategy.

Prioritize correctness, reliability, maintainability, and performance. Avoid superficial optimizations that only improve the benchmark without improving real-world execution.

Start by examining the existing project and understanding its architecture. Then determine the most effective path forward.