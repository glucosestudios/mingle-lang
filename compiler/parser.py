from dataclasses import dataclass
from lexer import tokenize, Token
from diagnostics import DiagnosticCollector, DiagnosticError, Span

@dataclass
class Node:
    kind: str
    value: object = None
    items: tuple = ()
    file: str = ""
    start_line: int = 0
    start_col: int = 0
    end_line: int = 0
    end_col: int = 0
    start_offset: int = 0
    end_offset: int = 0

# Backward compatibility alias
CompileError = DiagnosticError

LEVELS = [("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-"), ("*", "/")]
ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}

class Parser:
    def __init__(self, source, file, collector: DiagnosticCollector):
        self.file = file
        self.source = source
        self.collector = collector
        try:
            self.tokens = list(tokenize(source))
        except SyntaxError as error:
            parts = str(error).split(":", 2)
            line = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 1
            col = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 1
            msg = parts[2] if len(parts) >= 3 else str(error)
            span = Span(file=file, start_line=line, start_col=col, end_line=line, end_col=col)
            self.collector.error("E0001", span=span, message=msg)
            raise DiagnosticError(self.collector.diagnostics)
        self.pos = 0

    def current_token(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else self.tokens[-1]

    def node(self, kind, value=None, items=(), start_token=None, end_token=None):
        start = start_token or self.current_token()
        end = end_token or self.current_token()
        
        # Safely extract attributes whether the object is a Token or a Node
        start_line = getattr(start, 'line', getattr(start, 'start_line', 1))
        start_col = getattr(start, 'column', getattr(start, 'start_col', 1))
        start_offset = getattr(start, 'offset', getattr(start, 'start_offset', 0))
        
        end_line = getattr(end, 'line', getattr(end, 'end_line', 1))
        end_col = getattr(end, 'column', getattr(end, 'end_col', 1))
        end_text = getattr(end, 'text', '')
        end_offset = getattr(end, 'offset', getattr(end, 'end_offset', 0)) + len(end_text)
        
        return Node(
            kind=kind, value=value, items=tuple(items), file=self.file,
            start_line=start_line, start_col=start_col, start_offset=start_offset,
            end_line=end_line, end_col=end_col, end_offset=end_offset
        )

    def fail(self, message, code="E0001", token=None, **kwargs):
        t = token or self.current_token()
        span = Span(file=self.file, start_line=t.line, start_col=t.column, end_line=t.line, end_col=t.column)
        self.collector.error(code, span=span, message=message, **kwargs)
        raise DiagnosticError(self.collector.diagnostics)

    def accept(self, text):
        if self.current_token().kind == "PUNCT" and self.current_token().text == text:
            self.pos += 1
            return True
        return False

    def expect(self, text):
        if not self.accept(text):
            self.fail(f"expected '{text}', found '{self.current_token().text or 'end of file'}'")

    def program(self):
        statements = []
        while self.current_token().kind != "EOF":
            statements.append(self.statement())
        return statements

    def statement(self):
        first = self.expression()
        if self.current_token().kind == "NAME":
            name = self.dotted()
            self.expect("=")
            result = self.node("decl", name, (first, self.expression()), start_token=first)
        elif self.accept("="):
            if first.kind == "name":
                result = self.node("assign", first.value, (self.expression(),), start_token=first)
            elif first.kind == "index":
                result = self.node("assign_index", None, (first, self.expression()), start_token=first)
            else:
                self.fail("only a name or an indexed element can be assigned to", code="E0006")
        else:
            result = self.node("expr", None, (first,), start_token=first, end_token=first)
        self.expect(";")
        return result

    def dotted(self):
        if self.current_token().kind != "NAME":
            self.fail("expected a name")
        parts = [self.current_token().text]
        start = self.current_token()
        self.pos += 1
        while self.accept("."):
            if self.current_token().kind != "NAME":
                self.fail("expected a name after '.'")
            parts.append(self.current_token().text)
            self.pos += 1
        return ".".join(parts)

    def expression(self, level=0):
        if level == len(LEVELS):
            return self.unary()
        left = self.expression(level + 1)
        while self.current_token().kind == "PUNCT" and self.current_token().text in LEVELS[level]:
            operator = self.current_token().text
            self.pos += 1
            left = self.node("binary", operator, (left, self.expression(level + 1)), start_token=left, end_token=self.tokens[self.pos-1])
        return left

    def unary(self):
        for operator in ("-", "!"):
            if self.accept(operator):
                return self.node("unary", operator, (self.unary(),), start_token=self.tokens[self.pos-1])
        value = self.primary()
        while True:
            if self.accept("("):
                end_tok = self.tokens[self.pos-1]
                value = self.node("call", None, (value, *self.items()), start_token=value, end_token=end_tok)
            elif self.accept("["):
                index = self.expression()
                self.expect("]")
                value = self.node("index", None, (value, index), start_token=value, end_token=self.tokens[self.pos-1])
            else:
                return value

    def items(self):
        result = []
        while not self.accept(")"):
            item = self.expression()
            if self.current_token().kind == "NAME":
                item = self.node("param", self.current_token().text, (item,), start_token=item, end_token=self.current_token())
                self.pos += 1
            result.append(item)
            if not self.accept(","):
                self.expect(")")
                break
        return result

    def primary(self):
        token = self.current_token()
        if token.kind == "NUMBER":
            self.pos += 1
            return self.node("int", int(token.text), start_token=token, end_token=token)
        if token.kind == "STRING":
            self.pos += 1
            text, chars = token.text[1:-1], []
            i = 0
            while i < len(text):
                if text[i] == "\\":
                    if i + 1 >= len(text) or text[i + 1] not in ESCAPES:
                        self.fail(f"unknown escape {text[i + 1] if i + 1 < len(text) else 'EOF'}", code="E0001", token=token)
                    chars.append(ESCAPES[text[i + 1]])
                    i += 2
                else:
                    chars.append(text[i])
                    i += 1
            return self.node("str", "".join(chars), start_token=token, end_token=token)
        if token.kind == "NAME":
            return self.node("name", self.dotted(), start_token=token)
        if self.accept("("):
            items = self.items()
            end_tok = self.tokens[self.pos-1]
            if len(items) == 1 and items[0].kind != "param":
                return items[0]
            return self.node("group", None, items, start_token=token, end_token=end_tok)
        if self.accept("{"):
            body = []
            start_tok = token
            while not self.accept("}"):
                body.append(self.statement())
            return self.node("block", None, body, start_token=start_tok, end_token=self.tokens[self.pos-1])
        self.fail(f"unexpected '{token.text or 'end of file'}'", code="E0001")