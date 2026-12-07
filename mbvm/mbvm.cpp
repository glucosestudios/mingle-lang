// mbvm: the Mingle bytecode Virtual Machine (format version 2)
#include <charconv>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <stdexcept>
#include <string>
#include <variant>
#include <vector>

struct Tuple;
struct Closure;
struct Cell;
using Value = std::variant<std::monostate, bool, int64_t, std::string,
                           std::shared_ptr<Tuple>, std::shared_ptr<Closure>, std::shared_ptr<Cell>>;
struct Tuple { std::vector<Value> items; };
struct Closure { uint32_t function; std::vector<Value> captures; };
struct Cell { Value value; };

struct Instruction { uint8_t op; int32_t arg; };
struct Function { uint32_t args, captures, slots; std::vector<Instruction> code; };
struct Program { uint32_t entry; std::vector<Value> constants; std::vector<Function> functions; };

[[noreturn]] static void trap(const std::string& message) { throw std::runtime_error(message); }

// ---------- loading ----------
class Reader {
    std::string data;
    size_t pos = 0;
public:
    explicit Reader(std::string bytes) : data(std::move(bytes)) {}
    std::string bytes(size_t n) {
        if (n > data.size() - pos) trap("file is truncated");
        pos += n;
        return data.substr(pos - n, n);
    }
    uint64_t number(int size) {  // little-endian
        std::string raw = bytes(size);
        uint64_t n = 0;
        for (int i = size - 1; i >= 0; --i) n = (n << 8) | static_cast<uint8_t>(raw[i]);
        return n;
    }
    uint8_t u8() { return static_cast<uint8_t>(number(1)); }
    uint32_t u32() { return static_cast<uint32_t>(number(4)); }
    bool done() const { return pos == data.size(); }
};

static Program load(const char* path) {
    std::ifstream file(path, std::ios::binary);
    if (!file) trap(std::string("cannot open ") + path);
    Reader in(std::string(std::istreambuf_iterator<char>(file), {}));
    if (in.bytes(4) != "MGLB") trap("not a Mingle bytecode file");
    if (in.u32() != 2) trap("unsupported bytecode version");

    Program p;
    p.entry = in.u32();
    for (uint32_t i = 0, n = in.u32(); i < n; ++i) {
        uint8_t tag = in.u8();
        if (tag == 1) p.constants.emplace_back(in.bytes(in.u32()));
        else if (tag == 2) p.constants.emplace_back(static_cast<int64_t>(in.number(8)));
        else trap("unknown constant tag");
    }
    for (uint32_t i = 0, n = in.u32(); i < n; ++i) {
        Function f;
        f.args = in.u32();
        f.captures = in.u32();
        f.slots = in.u32();
        if (f.slots > 65536 || uint64_t(f.args) + f.captures > f.slots) trap("bad function header");
        for (uint32_t j = 0, length = in.u32(); j < length; ++j) {
            uint8_t op = in.u8();
            f.code.push_back({op, static_cast<int32_t>(in.u32())});
        }
        p.functions.push_back(std::move(f));
    }
    if (!in.done()) trap("unexpected data after the last function");
    if (p.entry >= p.functions.size()) trap("bad entry point");
    const Function& entry = p.functions[p.entry];
    if (entry.args || entry.captures) trap("the entry function cannot take inputs");
    return p;
}

// ---------- running ----------
struct Frame {
    const Function* function;
    size_t ip = 0;
    std::vector<Value> slots, stack;
};

static Value pop(Frame& f) {
    if (f.stack.empty()) trap("stack underflow");
    Value v = std::move(f.stack.back());
    f.stack.pop_back();
    return v;
}

template <class T> static T take(Frame& f) {
    Value v = pop(f);
    if (T* x = std::get_if<T>(&v)) return std::move(*x);
    trap("wrong value type");
}

static std::vector<Value> popMany(Frame& f, size_t n) {
    if (n > f.stack.size()) trap("stack underflow");
    std::vector<Value> out(f.stack.end() - n, f.stack.end());
    f.stack.resize(f.stack.size() - n);
    return out;
}

static size_t check(int32_t index, size_t size) {
    if (index < 0 || static_cast<size_t>(index) >= size) trap("index out of range");
    return static_cast<size_t>(index);
}

static Frame enter(const Program& p, const Closure& c, std::vector<Value> args) {
    const Function& fn = p.functions.at(c.function);
    if (args.size() != fn.args || c.captures.size() != fn.captures) trap("wrong number of inputs");
    Frame f{&fn, 0, std::move(args), {}};
    f.slots.insert(f.slots.end(), c.captures.begin(), c.captures.end());
    f.slots.resize(fn.slots);
    return f;
}

static void run(const Program& p) {
    std::vector<Frame> frames;
    frames.push_back(enter(p, Closure{p.entry, {}}, {}));

    while (!frames.empty()) {
        Frame& f = frames.back();  // invalid after frames changes
        if (f.ip >= f.function->code.size()) trap("ran past the end of a function");
        const Instruction in = f.function->code[f.ip++];
        auto push = [&f](Value v) {
            if (f.stack.size() >= 65536) trap("operand stack overflow");
            f.stack.push_back(std::move(v));
        };
        auto slot = [&]() -> Value& { return f.slots[check(in.arg, f.slots.size())]; };
        auto jump = [&]() { f.ip = check(in.arg, f.function->code.size()); };

        switch (in.op) {
        case 0x01: push(p.constants[check(in.arg, p.constants.size())]); break;
        case 0x02: push(in.arg != 0); break;
        case 0x03: push(std::monostate{}); break;
        case 0x04: {
            auto index = static_cast<uint32_t>(check(in.arg, p.functions.size()));
            push(std::make_shared<Closure>(Closure{index, {}}));
            break;
        }
        case 0x05: push(slot()); break;
        case 0x06: slot() = pop(f); break;
        case 0x07: slot() = std::make_shared<Cell>(); break;
        case 0x08: push(take<std::shared_ptr<Cell>>(f)->value); break;
        case 0x09: pop(f); break;
        case 0x0A: {
            auto cell = take<std::shared_ptr<Cell>>(f);
            cell->value = pop(f);
            break;
        }
        case 0x0B: {
            auto index = static_cast<uint32_t>(check(in.arg, p.functions.size()));
            auto captures = popMany(f, p.functions[index].captures);
            push(std::make_shared<Closure>(Closure{index, std::move(captures)}));
            break;
        }
        case 0x10: case 0x11: case 0x12: case 0x13: case 0x19: case 0x1A: {
            int64_t b = take<int64_t>(f), a = take<int64_t>(f);
            uint64_t x = a, y = b;  // unsigned, so overflow wraps
            if (in.op == 0x10) push(static_cast<int64_t>(x + y));
            else if (in.op == 0x11) push(static_cast<int64_t>(x - y));
            else if (in.op == 0x12) push(static_cast<int64_t>(x * y));
            else if (in.op == 0x19) push(a < b);
            else if (in.op == 0x1A) push(a <= b);
            else {
                if (b == 0) trap("division by zero");
                if (a == INT64_MIN && b == -1) trap("division overflow");
                push(a / b);
            }
            break;
        }
        case 0x18: {
            Value b = pop(f), a = pop(f);
            if (a.index() != b.index() || a.index() < 1 || a.index() > 3) trap("wrong value type");
            push(a == b);
            break;
        }
        case 0x1B: push(!take<bool>(f)); break;
        case 0x1C: {
            auto b = take<std::string>(f), a = take<std::string>(f);
            push(a == b);
            break;
        }
        case 0x20: {
            auto b = take<std::string>(f), a = take<std::string>(f);
            if (a.size() + b.size() > (1u << 26)) trap("string too long");
            push(a + b);
            break;
        }
        case 0x21: push(static_cast<int64_t>(take<std::string>(f).size())); break;
        case 0x22: {
            int64_t i = take<int64_t>(f);
            auto s = take<std::string>(f);
            bool inside = i >= 0 && static_cast<uint64_t>(i) < s.size();
            push(inside ? std::string(1, s[i]) : std::string());
            break;
        }
        case 0x25: {
            int64_t end = take<int64_t>(f), start = take<int64_t>(f);
            auto s = take<std::string>(f);
            int64_t lo = start < 0 ? 0 : start, hi = end > int64_t(s.size()) ? int64_t(s.size()) : end;
            push(lo < hi ? s.substr(size_t(lo), size_t(hi - lo)) : std::string());
            break;
        }
        case 0x23: push(std::to_string(take<int64_t>(f))); break;
        case 0x24: {
            auto s = take<std::string>(f);
            int64_t n = 0;
            auto [end, error] = std::from_chars(s.data(), s.data() + s.size(), n);
            if (error != std::errc() || end != s.data() + s.size()) trap("not an int: " + s);
            push(n);
            break;
        }
        case 0x30: jump(); break;
        case 0x31: if (!take<bool>(f)) jump(); break;
        case 0x40: case 0x42: {
            if (in.arg < 0) trap("bad argument count");
            auto args = popMany(f, in.arg);
            auto closure = take<std::shared_ptr<Closure>>(f);
            Frame next = enter(p, *closure, std::move(args));
            if (in.op == 0x42) {
                f = std::move(next);
            } else {
                if (frames.size() >= 100000) trap("call stack overflow");
                frames.push_back(std::move(next));
            }
            break;
        }
        case 0x41: {
            Value result = pop(f);
            frames.pop_back();
            if (!frames.empty()) frames.back().stack.push_back(std::move(result));
            break;
        }
        case 0x50: std::cout << take<std::string>(f); break;
        case 0x51: {
            std::cout.flush();
            std::string line;
            bool ok = static_cast<bool>(std::getline(std::cin, line));
            push(std::make_shared<Tuple>(Tuple{{Value(line), Value(ok)}}));
            break;
        }
        case 0x60: {
            if (in.arg < 0) trap("bad tuple size");
            push(std::make_shared<Tuple>(Tuple{popMany(f, in.arg)}));
            break;
        }
        case 0x61: {
            auto tuple = take<std::shared_ptr<Tuple>>(f);
            push(tuple->items[check(in.arg, tuple->items.size())]);
            break;
        }
        default: trap("unknown opcode " + std::to_string(in.op));
        }
    }
}

int main(int argc, char** argv) {
    if (argc != 2) {
        std::cerr << "usage: mbvm program.mgb\n";
        return 2;
    }
    try {
        run(load(argv[1]));
    } catch (const std::exception& error) {
        std::cout.flush();
        std::cerr << "mbvm: " << error.what() << "\n";
        return 1;
    }
    return 0;
}
