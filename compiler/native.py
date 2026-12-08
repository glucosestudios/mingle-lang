"""Native back end: compiler instructions -> LLVM IR -> machine code.

The front end (lexer, parser, type checker, macro expansion) is untouched and
still produces instructions. Those instructions are already statically typed and their
operand stack depth is fixed at every instruction, so they translate directly:

* every value is one i64 (int, bool 0/1, void 0, or a pointer to a heap object)
* each local slot and each operand stack position becomes an alloca, which
  LLVM's mem2reg/SROA turns into SSA registers
* a callee that is known at compile time (PUSH_FUNC ... CALL) becomes a direct
  call that LLVM can inline; a self tail call becomes a loop; every other tail
  call is a guaranteed `musttail` call
* variables that no closure captures are demoted from heap cells to registers
"""
import subprocess
import sys
import tempfile
from pathlib import Path

from parser import CompileError

RUNTIME = Path(__file__).resolve().parent.parent / "runtime"

BINARY = {"ADD": "add", "SUB": "sub", "MUL": "mul"}
COMPARE = {"LT": "slt", "LE": "sle", "EQ": "eq"}
STRING_CALLS = {
    "CONCAT": "mg_concat", 
    "CHAR_AT": "mg_char_at", 
    "STR_EQ": "mg_str_eq",
    "NET_CONNECT": "mg_net_connect",
    "NET_LISTEN": "mg_net_listen",
    "NET_ACCEPT": "mg_net_accept",
    "NET_SEND": "mg_net_send",
    "NET_RECV": "mg_net_recv",
    "CRYPTO_SHA256": "mg_crypto_sha256",
    "CRYPTO_MD5": "mg_crypto_md5",
    "CRYPTO_RANDOM": "mg_crypto_random_bytes"
}
JUMPS = ("JUMP", "JUMP_IF_FALSE")
ENDS = ("JUMP", "JUMP_IF_FALSE", "RET", "TAILCALL")

DECLARATIONS = """\
declare i64 @mg_alloc(i64) nounwind
declare i64 @mg_concat(i64, i64) nounwind
declare i64 @mg_char_at(i64, i64) nounwind memory(read)
declare i64 @mg_slice(i64, i64, i64) nounwind
declare i64 @mg_str_eq(i64, i64) nounwind memory(read)
declare i64 @mg_int_to_str(i64) nounwind
declare i64 @mg_str_to_int(i64) nounwind
declare void @mg_write(i64) nounwind
declare i64 @mg_read_line() nounwind
declare void @mg_trap_div_zero() noreturn cold nounwind
declare void @mg_trap_div_overflow() noreturn cold nounwind
declare void @mg_stack_overflow() noreturn cold nounwind
declare ptr @llvm.frameaddress.p0(i32) nounwind
@mg_stack_limit = external global i64
declare void @mg_rl_init_window(i64, i64, i64) nounwind
declare void @mg_rl_close_window() nounwind
declare i64 @mg_rl_window_should_close() nounwind
declare void @mg_rl_set_target_fps(i64) nounwind
declare void @mg_rl_begin_drawing() nounwind
declare void @mg_rl_end_drawing() nounwind
declare void @mg_rl_clear_background(i64) nounwind
declare void @mg_rl_draw_rectangle(i64, i64, i64, i64, i64) nounwind
declare void @mg_rl_draw_text(i64, i64, i64, i64, i64) nounwind
declare void @mg_rl_draw_line(i64, i64, i64, i64, i64) nounwind
declare void @mg_rl_draw_circle(i64, i64, i64, i64) nounwind
declare i64 @mg_rl_is_key_pressed(i64) nounwind
declare i64 @mg_rl_is_key_down(i64) nounwind
declare void @mg_rnd_seed(i64) nounwind
declare i64  @mg_rnd_int(i64, i64) nounwind
declare i64  @mg_time_now() nounwind
declare i64  @mg_time_millis() nounwind
declare void @mg_time_sleep(i64) nounwind
declare i64 @mg_arr_create(i64) nounwind
declare i64 @mg_arr_get(i64, i64) nounwind
declare void @mg_arr_set(i64, i64, i64) nounwind
declare i64 @mg_arr_len(i64) nounwind
declare i64 @mg_net_connect(i64, i64) nounwind
declare i64 @mg_net_listen(i64) nounwind
declare i64 @mg_net_accept(i64) nounwind
declare i64 @mg_net_send(i64, i64) nounwind
declare i64 @mg_net_recv(i64, i64) nounwind
declare void @mg_net_close(i64) nounwind
declare i64 @mg_crypto_sha256(i64) nounwind
declare i64 @mg_crypto_md5(i64) nounwind
declare i64 @mg_crypto_random_bytes(i64) nounwind
"""


def effect(op, arg, stack, functions):
    """Stack after op. Each entry is the index of a function known at compile time, or None."""
    s = list(stack)
    if op in ("PUSH_CONST", "PUSH_BOOL", "PUSH_VOID", "LOAD", "READ_LINE"):
        s.append(None)
    elif op == "PUSH_FUNC":
        s.append(arg)
    elif op in ("STORE", "POP", "WRITE", "JUMP_IF_FALSE"):
        s.pop()
    elif op == "CELL_SET":
        del s[-2:]
    elif op == "CLOSURE":
        n = functions[arg].captures
        del s[len(s) - n:]
        s.append(None)
    elif op in ("ADD", "SUB", "MUL", "DIV", "EQ", "LT", "LE", "CONCAT", "CHAR_AT", "STR_EQ"):
        s.pop()
        s[-1] = None
    elif op == "STR_SLICE":
        del s[-2:]
        s[-1] = None
    elif op in ("NOT", "STR_LEN", "INT_TO_STR", "STR_TO_INT", "CELL_GET", "GET"):
        s[-1] = None
    elif op == "ARR_CREATE":
        s.pop()
        s.append(None)                          # 1 -> 1 (size -> array)
    elif op == "ARR_GET":
        s.pop()
        s[-1] = None                            # 2 -> 1 (array, index -> element)
    elif op == "ARR_SET":
        del s[-3:]                              # 3 -> 0 (array, index, value -> void)
    elif op == "ARR_LEN":
        s[-1] = None                            # 1 -> 1 (array -> length)
    elif op == "CALL":
        del s[len(s) - arg:]
        s[-1] = None
    elif op == "MAKE_TUPLE":
        del s[len(s) - arg:]
        s.append(None)
    elif op in ("RL_CLOSE", "RL_BEGIN", "RL_END"):
        pass                                    # 0 → void
    elif op in ("RL_SET_FPS", "RL_CLEAR", "RND_SEED", "TIME_SLEEP"):
        s.pop()                                 # 1 → void
    elif op in ("RL_KEY_PRESSED", "RL_KEY_DOWN"):
        s.pop()
        s.append(None)                          # 1 → bool
    elif op == "RL_SHOULD_CLOSE":
        s.append(None)                          # 0 → bool
    elif op == "RL_INIT":
        del s[-3:]                              # 3 → void
    elif op in ("RL_RECT", "RL_TEXT", "RL_LINE"):
        del s[-5:]                              # 5 → void
    elif op == "RL_CIRCLE":
        del s[-4:]                              # 4 → void

    # new time / random
    elif op in ("TIME_NOW", "TIME_MILLIS"):
        s.append(None)                          # 0 → int
    elif op == "RND_INT":
        del s[-2:]
        s.append(None)  
        
    elif op == "NET_CLOSE":
        s.pop()  # 1 -> 0
    elif op in ("NET_CONNECT", "NET_SEND", "NET_RECV"):
        s.pop()
        s[-1] = None  # 2 -> 1
    elif op in ("NET_LISTEN", "NET_ACCEPT", "CRYPTO_SHA256", "CRYPTO_MD5", "CRYPTO_RANDOM"):
        s[-1] = None  # 1 -> 1

    elif op not in ("NEW_CELL", "JUMP", "RET", "TAILCALL"):
        raise CompileError(f"native: unsupported instruction {op}")
    return s


def analyse(function, functions):
    """Reachable instructions with the (known-function) stack in front of each."""
    code, states, work = function.code, {0: ()}, [0]
    while work:
        pc = work.pop()
        op, arg = code[pc]
        after = tuple(effect(op, arg, states[pc], functions))
        if op in ("RET", "TAILCALL"):
            continue
        targets = ([arg] if op == "JUMP" else [pc + 1, arg] if op == "JUMP_IF_FALSE" else [pc + 1])
        for target in targets:
            if target not in states:
                states[target] = after
                work.append(target)
            elif states[target] != after:
                if len(states[target]) != len(after):
                    raise CompileError("native: inconsistent stack depth")
                merged = tuple(a if a == b else None for a, b in zip(states[target], after))
                if merged != states[target]:
                    states[target] = merged
                    work.append(target)
    return states


def demotable_cells(function):
    """Cells that are only read and written in place can live in a register."""
    code = function.code
    first = function.args + function.captures
    cells = {arg for op, arg in code if op == "NEW_CELL" and arg >= first}
    for pc, (op, arg) in enumerate(code):
        if op == "LOAD" and arg in cells:
            if pc + 1 >= len(code) or code[pc + 1][0] not in ("CELL_GET", "CELL_SET"):
                cells.discard(arg)
    return cells


def string_literal(data):
    body = "".join(chr(b) if 32 <= b < 127 and b not in (34, 92) else f"\\{b:02X}" for b in data)
    return f'c"{body}\\00"'


class Emitter:
    def __init__(self, entry, constants, functions):
        self.entry, self.constants, self.functions = entry, constants, functions
        self.arity = max([f.args for f in functions] + [0])
        self.lines = []

    def generate(self):
        out = [DECLARATIONS]
        for i, value in enumerate(self.constants):
            if isinstance(value, str):
                data = value.encode()
                out.append(f"@s.{i} = private unnamed_addr constant {{ i64, [{len(data) + 1} x i8] }} "
                           f"{{ i64 {len(data)}, [{len(data) + 1} x i8] {string_literal(data)} }}, align 8")
        for i in range(len(self.functions)):
            out.append(f"@c.{i} = private unnamed_addr constant [1 x ptr] [ptr @f.{i}]")
        for i, function in enumerate(self.functions):
            out.append(self.function(i, function))
        pads = ", ".join(["i64 0"] * (self.arity + 1))
        out.append(f"define i64 @mgl_entry() {{\n  %r = call i64 @f.{self.entry}({pads})\n  ret i64 %r\n}}")
        return "\n".join(out) + "\n"

    def signature(self):
        return ", ".join(["i64 %env"] + [f"i64 %a{i}" for i in range(self.arity)])

    def function(self, index, function):
        self.n = 0
        code, functions = function.code, self.functions
        states = analyse(function, functions)
        demoted = demotable_cells(function)
        depth_max = max([len(s) for s in states.values()] + [1]) + 1
        leaders = {0}
        for pc in states:
            op, arg = code[pc]
            if op in JUMPS:
                leaders.add(arg)
            if op in ENDS:
                leaders.add(pc + 1)
        has_calls = any(code[pc][0] == "CALL" for pc in states)

        L = []
        emit = L.append

        def tmp():
            self.n += 1
            return f"%v{self.n}"

        def push(d, value):
            emit(f"  store i64 {value}, ptr %t{d}")

        def pop(d):
            v = tmp()
            emit(f"  {v} = load i64, ptr %t{d}")
            return v

        def pointer(value):
            p = tmp()
            emit(f"  {p} = inttoptr i64 {value} to ptr")
            return p

        def load_at(value, word):
            p = pointer(value)
            if word:
                q = tmp()
                emit(f"  {q} = getelementptr inbounds i64, ptr {p}, i64 {word}")
                p = q
            v = tmp()
            emit(f"  {v} = load i64, ptr {p}")
            return v

        def store_at(value, word, what):
            p = pointer(value)
            if word:
                q = tmp()
                emit(f"  {q} = getelementptr inbounds i64, ptr {p}, i64 {word}")
                p = q
            emit(f"  store i64 {what}, ptr {p}")

        def boolean(cond):
            v = tmp()
            emit(f"  {v} = zext i1 {cond} to i64")
            return v

        def call_args(base, n):
            args = [pop(base + i) for i in range(n)]
            return args + ["0"] * (self.arity - n)

        emit(f"define i64 @f.{index}({self.signature()}) {{")
        emit("entry:")
        for s in range(function.slots):
            emit(f"  %s{s} = alloca i64")
            emit(f"  store i64 0, ptr %s{s}")
        for d in range(depth_max):
            emit(f"  %t{d} = alloca i64")
        for i in range(function.args):
            emit(f"  store i64 %a{i}, ptr %s{i}")
        for k in range(function.captures):
            v = load_at("%env", 1 + k)
            emit(f"  store i64 {v}, ptr %s{function.args + k}")
        if has_calls:
            emit("  %fa = call ptr @llvm.frameaddress.p0(i32 0)")
            emit("  %fi = ptrtoint ptr %fa to i64")
            emit("  %lim = load i64, ptr @mg_stack_limit")
            emit("  %over = icmp ult i64 %fi, %lim")
            emit("  br i1 %over, label %overflow, label %bb0")
            emit("overflow:\n  call void @mg_stack_overflow()\n  unreachable")
        else:
            emit("  br label %bb0")

        skip, terminated = set(), True
        for pc in sorted(states):
            if pc in skip:
                continue
            if pc in leaders:
                if not terminated:
                    emit(f"  br label %bb{pc}")
                emit(f"bb{pc}:")
                terminated = False
            op, arg = code[pc]
            d = len(states[pc])               # stack depth in front of this instruction
            if op == "PUSH_CONST":
                value = self.constants[arg]
                push(d, f"ptrtoint (ptr @s.{arg} to i64)" if isinstance(value, str) else str(value))
            elif op == "PUSH_BOOL":
                push(d, str(arg))
            elif op == "PUSH_VOID":
                push(d, "0")
            elif op == "PUSH_FUNC":
                push(d, f"ptrtoint (ptr @c.{arg} to i64)")
            elif op == "LOAD" and arg in demoted:
                follow = code[pc + 1][0]
                skip.add(pc + 1)
                if follow == "CELL_GET":
                    v = tmp()
                    emit(f"  {v} = load i64, ptr %s{arg}")
                    push(d, v)
                else:                         # CELL_SET: the value is already on the stack
                    emit(f"  store i64 {pop(d - 1)}, ptr %s{arg}")
            elif op == "LOAD":
                v = tmp()
                emit(f"  {v} = load i64, ptr %s{arg}")
                push(d, v)
            elif op == "STORE":
                emit(f"  store i64 {pop(d - 1)}, ptr %s{arg}")
            elif op == "NEW_CELL":
                if arg in demoted:
                    emit(f"  store i64 0, ptr %s{arg}")
                else:
                    v = tmp()
                    emit(f"  {v} = call i64 @mg_alloc(i64 1)")
                    emit(f"  store i64 {v}, ptr %s{arg}")
            elif op == "CELL_GET":
                push(d - 1, load_at(pop(d - 1), 0))
            elif op == "CELL_SET":
                store_at(pop(d - 1), 0, pop(d - 2))
            elif op == "POP":
                pass
            elif op == "CLOSURE":
                n = functions[arg].captures
                v = tmp()
                emit(f"  {v} = call i64 @mg_alloc(i64 {1 + n})")
                store_at(v, 0, f"ptrtoint (ptr @f.{arg} to i64)")
                for i in range(n):
                    store_at(v, 1 + i, pop(d - n + i))
                push(d - n, v)
            elif op in BINARY:
                r = tmp()
                emit(f"  {r} = {BINARY[op]} i64 {pop(d - 2)}, {pop(d - 1)}")
                push(d - 2, r)
            elif op in COMPARE:
                c = tmp()
                emit(f"  {c} = icmp {COMPARE[op]} i64 {pop(d - 2)}, {pop(d - 1)}")
                push(d - 2, boolean(c))
            elif op == "NOT":
                r = tmp()
                emit(f"  {r} = xor i64 {pop(d - 1)}, 1")
                push(d - 1, r)
            elif op == "DIV":
                a, b = pop(d - 2), pop(d - 1)
                zero, other, bad, ok = tmp(), tmp(), tmp(), tmp()
                emit(f"  {zero} = icmp eq i64 {b}, 0")
                emit(f"  br i1 {zero}, label %z{pc}, label %n{pc}")
                emit(f"z{pc}:\n  call void @mg_trap_div_zero()\n  unreachable")
                emit(f"n{pc}:")
                emit(f"  {other} = icmp eq i64 {b}, -1")
                emit(f"  {bad} = icmp eq i64 {a}, -9223372036854775808")
                both = tmp()
                emit(f"  {both} = and i1 {other}, {bad}")
                emit(f"  br i1 {both}, label %o{pc}, label %d{pc}")
                emit(f"o{pc}:\n  call void @mg_trap_div_overflow()\n  unreachable")
                emit(f"d{pc}:")
                emit(f"  {ok} = sdiv i64 {a}, {b}")
                push(d - 2, ok)
            elif op in STRING_CALLS:
                r = tmp()
                emit(f"  {r} = call i64 @{STRING_CALLS[op]}(i64 {pop(d - 2)}, i64 {pop(d - 1)})")
                push(d - 2, r)
            elif op == "STR_SLICE":
                r = tmp()
                emit(f"  {r} = call i64 @mg_slice(i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
                push(d - 3, r)
            elif op == "STR_LEN":
                push(d - 1, load_at(pop(d - 1), 0))
            elif op in ("INT_TO_STR", "STR_TO_INT"):
                r = tmp()
                name = "mg_int_to_str" if op == "INT_TO_STR" else "mg_str_to_int"
                emit(f"  {r} = call i64 @{name}(i64 {pop(d - 1)})")
                push(d - 1, r)
            elif op == "WRITE":
                emit(f"  call void @mg_write(i64 {pop(d - 1)})")
            elif op == "READ_LINE":
                r = tmp()
                emit(f"  {r} = call i64 @mg_read_line()")
                push(d, r)
            elif op == "MAKE_TUPLE":
                v = tmp()
                emit(f"  {v} = call i64 @mg_alloc(i64 {arg})")
                for i in range(arg):
                    store_at(v, i, pop(d - arg + i))
                push(d - arg, v)
            elif op == "GET":
                push(d - 1, load_at(pop(d - 1), arg))
            elif op == "ARR_CREATE":
                r = tmp()
                emit(f"  {r} = call i64 @mg_arr_create(i64 {pop(d - 1)})")
                push(d - 1, r)
            elif op == "ARR_GET":
                r = tmp()
                emit(f"  {r} = call i64 @mg_arr_get(i64 {pop(d - 2)}, i64 {pop(d - 1)})")
                push(d - 2, r)
            elif op == "ARR_SET":
                emit(f"  call void @mg_arr_set(i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
            elif op == "ARR_LEN":
                r = tmp()
                emit(f"  {r} = call i64 @mg_arr_len(i64 {pop(d - 1)})")
                push(d - 1, r)
            elif op == "JUMP":
                emit(f"  br label %bb{arg}")
                terminated = True
            elif op == "JUMP_IF_FALSE":
                c = tmp()
                emit(f"  {c} = icmp eq i64 {pop(d - 1)}, 0")
                emit(f"  br i1 {c}, label %bb{arg}, label %bb{pc + 1}")
                terminated = True
            elif op == "RET":
                emit(f"  ret i64 {pop(d - 1)}")
                terminated = True
            elif op in ("CALL", "TAILCALL"):
                known = states[pc][d - 1 - arg]
                args = call_args(d - arg, arg)
                if op == "TAILCALL" and known == index and function.captures == 0:
                    for i in range(arg):
                        emit(f"  store i64 {args[i]}, ptr %s{i}")
                    emit("  br label %bb0")
                    terminated = True
                    continue
                if known is not None:
                    target, env = f"@f.{known}", "0"
                else:
                    env = pop(d - 1 - arg)
                    target = tmp()
                    emit(f"  {target} = load ptr, ptr {pointer(env)}")
                r = tmp()
                joined = ", ".join([f"i64 {env}"] + [f"i64 {a}" for a in args])
                if op == "TAILCALL":
                    emit(f"  {r} = musttail call i64 {target}({joined})")
                    emit(f"  ret i64 {r}")
                    terminated = True
                else:
                    emit(f"  {r} = call i64 {target}({joined})")
                    push(d - 1 - arg, r)
            elif op == "RL_INIT":
                # stack: width, height, title
                emit(f"  call void @mg_rl_init_window(i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
            elif op == "RL_CLOSE":
                emit("  call void @mg_rl_close_window()")
            elif op == "RL_SHOULD_CLOSE":
                r = tmp()
                emit(f"  {r} = call i64 @mg_rl_window_should_close()")
                push(d, r)
            elif op == "RL_SET_FPS":
                emit(f"  call void @mg_rl_set_target_fps(i64 {pop(d - 1)})")
            elif op == "RL_BEGIN":
                emit("  call void @mg_rl_begin_drawing()")
            elif op == "RL_END":
                emit("  call void @mg_rl_end_drawing()")
            elif op == "RL_CLEAR":
                emit(f"  call void @mg_rl_clear_background(i64 {pop(d - 1)})")
            elif op == "RL_RECT":
                # stack: x, y, w, h, color
                emit(f"  call void @mg_rl_draw_rectangle(i64 {pop(d - 5)}, i64 {pop(d - 4)}, i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
            elif op == "RL_TEXT":
                # stack: text, x, y, fontSize, color
                emit(f"  call void @mg_rl_draw_text(i64 {pop(d - 5)}, i64 {pop(d - 4)}, i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
            elif op == "RL_LINE":
                emit(f"  call void @mg_rl_draw_line(i64 {pop(d - 5)}, i64 {pop(d - 4)}, i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
            elif op == "RL_CIRCLE":
                # stack: cx, cy, radius, color
                emit(f"  call void @mg_rl_draw_circle(i64 {pop(d - 4)}, i64 {pop(d - 3)}, i64 {pop(d - 2)}, i64 {pop(d - 1)})")
            elif op == "RL_KEY_PRESSED":
                r = tmp()
                emit(f"  {r} = call i64 @mg_rl_is_key_pressed(i64 {pop(d - 1)})")
                push(d - 1, r)
            elif op == "RL_KEY_DOWN":
                r = tmp()
                emit(f"  {r} = call i64 @mg_rl_is_key_down(i64 {pop(d - 1)})")
                push(d - 1, r)
            elif op == "RND_SEED":
                emit(f"  call void @mg_rnd_seed(i64 {pop(d - 1)})")
            elif op == "RND_INT":
                r = tmp()
                emit(f"  {r} = call i64 @mg_rnd_int(i64 {pop(d - 2)}, i64 {pop(d - 1)})")
                push(d - 2, r)
            elif op == "TIME_NOW":
                r = tmp()
                emit(f"  {r} = call i64 @mg_time_now()")
                push(d, r)
            elif op == "TIME_MILLIS":
                r = tmp()
                emit(f"  {r} = call i64 @mg_time_millis()")
                push(d, r)
            elif op == "TIME_SLEEP":
                emit(f"  call void @mg_time_sleep(i64 {pop(d - 1)})")
            
            elif op == "NET_CONNECT":
                arg1 = pop(depth)
                arg2 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_net_connect(i64 {arg2}, i64 {arg1})")
                push(depth, v)
            elif op == "NET_LISTEN":
                arg1 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_net_listen(i64 {arg1})")
                push(depth, v)
            elif op == "NET_ACCEPT":
                arg1 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_net_accept(i64 {arg1})")
                push(depth, v)
            elif op == "NET_SEND":
                arg1 = pop(depth)
                arg2 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_net_send(i64 {arg2}, i64 {arg1})")
                push(depth, v)
            elif op == "NET_RECV":
                arg1 = pop(depth)
                arg2 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_net_recv(i64 {arg2}, i64 {arg1})")
                push(depth, v)
            elif op == "NET_CLOSE":
                arg1 = pop(depth)
                emit(f" call void @mg_net_close(i64 {arg1})")
            elif op == "CRYPTO_SHA256":
                arg1 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_crypto_sha256(i64 {arg1})")
                push(depth, v)
            elif op == "CRYPTO_MD5":
                arg1 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_crypto_md5(i64 {arg1})")
                push(depth, v)
            elif op == "CRYPTO_RANDOM":
                arg1 = pop(depth)
                v = tmp()
                emit(f" {v} = call i64 @mg_crypto_random_bytes(i64 {arg1})")
                push(depth, v)
        emit("}")
        return f"; {function.name}\n" + "\n".join(L)


def generate_ir(entry, constants, functions):
    return Emitter(entry, constants, functions).generate()


def build_object(ir, opt=3):
    try:
        import llvmlite.binding as llvm
    except ImportError:
        raise CompileError("native compilation needs llvmlite: pip install llvmlite")
    llvm.initialize_native_target()
    llvm.initialize_native_asmprinter()
    target_machine = llvm.Target.from_default_triple().create_target_machine(
        opt=opt, reloc="pic", codemodel="default")
    module = llvm.parse_assembly(ir)
    module.verify()
    if opt:
        options = llvm.create_pipeline_tuning_options(speed_level=opt)
        builder = llvm.create_pass_builder(target_machine, options)
        builder.getModulePassManager().run(module, builder)
    return target_machine.emit_object(module), str(module)


def link(ir, output, opt=3, keep_ir=None):
    obj, optimised = build_object(ir, opt)
    if keep_ir:
        Path(keep_ir).write_text(optimised)
    with tempfile.TemporaryDirectory() as work:
        object_file = Path(work) / "program.o"
        object_file.write_bytes(obj)
        command = [
            "cc", "-O2", "-o", str(output),
            str(object_file),
            str(RUNTIME / "mgrt.c"),
            str(RUNTIME / "raylib_wrap.c"),
            str(RUNTIME / "extra_wrap.c"),
            str(RUNTIME / "net.c"),
            str(RUNTIME / "crypto.c"),
            "-lraylib", "-lm", "-ldl", "-lpthread", "-lGL", "-lX11",
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            sys.exit(f"error: linking failed\n{result.stderr}")
