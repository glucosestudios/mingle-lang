import re
import sys
from dataclasses import dataclass

SPEC = [
    ("COMMENT", r"#[^\n]*"),
    ("NEWLINE", r"\n"),
    ("SPACE", r"[ \t\r]+"),
    ("STRING", r'"(?:\\.|[^"\\\n])*"'),
    ("NUMBER", r"\d+"),
    ("NAME", r"[A-Za-z_]\w*"),
    ("PUNCT", r"==|!=|<=|>=|&&|\|\||[-+*/=<>!(){}\[\],;.]"),
    ("ERROR", r"."),
]
PATTERN = re.compile("|".join(f"(?P<{name}>{regex})" for name, regex in SPEC))

@dataclass
class Token:
    kind: str
    text: str
    line: int
    column: int
    offset: int

def tokenize(source):
    line, line_start = 1, 0
    for match in PATTERN.finditer(source):
        kind, column = match.lastgroup, match.start() - line_start + 1
        offset = match.start()
        if kind == "NEWLINE":
            line, line_start = line + 1, match.end()
        elif kind == "ERROR":
            raise SyntaxError(f"{line}:{column}: unexpected {match.group()!r}")
        elif kind not in ("SPACE", "COMMENT"):
            yield Token(kind, match.group(), line, column, offset)
    yield Token("EOF", "", line, len(source) - line_start + 1, len(source))

if __name__ == "__main__":
    with open(sys.argv[1]) as file:
        for token in tokenize(file.read()):
            print(token)