"""The MbVM file format (see mbvm-bytecode.md)."""
import struct

OPCODES = {
    "PUSH_CONST": 0x01, "PUSH_BOOL": 0x02, "PUSH_VOID": 0x03, "PUSH_FUNC": 0x04,
    "LOAD": 0x05, "STORE": 0x06, "NEW_CELL": 0x07, "CELL_GET": 0x08, "POP": 0x09,
    "CELL_SET": 0x0A, "CLOSURE": 0x0B, "ADD": 0x10, "SUB": 0x11, "MUL": 0x12,
    "DIV": 0x13, "EQ": 0x18, "LT": 0x19, "LE": 0x1A, "NOT": 0x1B, "STR_EQ": 0x1C, "CONCAT": 0x20,
    "STR_LEN": 0x21, "CHAR_AT": 0x22, "INT_TO_STR": 0x23, "STR_TO_INT": 0x24, "STR_SLICE": 0x25,
    "JUMP": 0x30, "JUMP_IF_FALSE": 0x31, "CALL": 0x40, "RET": 0x41, "TAILCALL": 0x42,
    "WRITE": 0x50, "READ_LINE": 0x51, "MAKE_TUPLE": 0x60, "GET": 0x61,
}
NAMES = {code: name for name, code in OPCODES.items()}


def encode(entry, constants, functions):
    out = [b"MGLB", struct.pack("<III", 2, entry, len(constants))]
    for value in constants:
        if isinstance(value, str):
            data = value.encode()
            out.append(struct.pack("<BI", 1, len(data)) + data)
        else:
            out.append(struct.pack("<Bq", 2, value))
    out.append(struct.pack("<I", len(functions)))
    for f in functions:
        out.append(struct.pack("<IIII", f.args, f.captures, f.slots, len(f.code)))
        out.extend(struct.pack("<Bi", OPCODES[op], arg) for op, arg in f.code)
    return b"".join(out)


def disassemble(constants, functions):
    lines = [f"constant {i}: {value!r}" for i, value in enumerate(constants)]
    for i, f in enumerate(functions):
        lines.append(f"\nfn {i} {f.name} (args {f.args}, captures {f.captures}, slots {f.slots})")
        lines.extend(f"  {n:4} {op} {arg}" for n, (op, arg) in enumerate(f.code))
    return "\n".join(lines)
