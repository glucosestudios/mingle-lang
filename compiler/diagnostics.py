import sys
import json
import os
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any

@dataclass
class Span:
    file: str
    start_line: int
    start_col: int
    end_line: int
    end_col: int
    start_offset: int = 0
    end_offset: int = 0

@dataclass
class Diagnostic:
    code: str
    severity: str
    title: str
    message: str
    span: Optional[Span] = None
    help: Optional[str] = None
    notes: List[str] = field(default_factory=list)

class DiagnosticError(Exception):
    def __init__(self, diagnostics: List[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__(f"{len(diagnostics)} diagnostic(s)")

DIAGNOSTICS_DB = {
    "E0001": {"title": "Syntax error", "message": "Unexpected token or invalid syntax.", "help": "Check the language specification for correct syntax."},
    "E0002": {"title": "Unknown name", "message": "The name '{name}' has not been declared or imported in this scope.", "help": "Check the spelling or declare the name before using it."},
    "E0003": {"title": "Incomplete function type", "message": "This declaration requires an explicit function type.", "help": "Use the full form: types.function((inputs), output)"},
    "E0004": {"title": "Type mismatch", "message": "Expected '{expected}', found '{found}'.", "help": "Check the declared variable type or the value being assigned."},
    "E0005": {"title": "Invalid function call", "message": "Expected {expected} inputs, got {found}.", "help": "Check the function signature and provide the correct number of arguments."},
    "E0006": {"title": "Invalid assignment", "message": "Only a name or an indexed element can be assigned to.", "help": "Ensure the left-hand side is a mutable variable or array element."},
    "E0007": {"title": "Unused expression result", "message": "This expression produces a '{type}', but its value is ignored.", "help": "Use the result, assign it to a variable, or explicitly discard it."},
    "E0008": {"title": "Top-level restriction", "message": "Only use() and declarations are allowed at the top level.", "help": "Move expressions inside a function body."},
    "E0009": {"title": "Duplicate declaration", "message": "The name '{name}' is already declared in this scope.", "help": "Use a different name or remove the duplicate declaration."},
    "E0010": {"title": "Missing entry point", "message": "No entry point found.", "help": "Add 'types.function std.entry = main;' to your program."},
    "E0011": {"title": "Invalid core access", "message": ".mgl files cannot access core.", "help": "Move this code to a .mgllib file."},
    "E0026": {"title": "File read error", "message": "Cannot read {file}: {error}.", "help": "Check if the file exists and is readable."},
    "E0027": {"title": "Invalid use path", "message": "use() paths must start with ':/'.", "help": "Use the correct module path format."},
    "E0028": {"title": "Invalid entry point", "message": "The entry function cannot take inputs.", "help": "Define the entry function with no parameters."},
    "E0029": {"title": "Invalid entry declaration", "message": "std.entry must be a function name or a std.function(...) expression.", "help": "Assign a valid function to std.entry."},
    "E0030": {"title": "Invalid top-level value", "message": "Top-level values must be std.function(...).", "help": "Wrap the value in a std.function declaration."},
}

def get_diagnostic_info(code: str) -> Dict[str, str]:
    return DIAGNOSTICS_DB.get(code, {"title": "Unknown error", "message": "An unknown error occurred.", "help": ""})

class DiagnosticCollector:
    def __init__(self):
        self.diagnostics: List[Diagnostic] = []
        self.has_error = False

    def add(self, diag: Diagnostic):
        self.diagnostics.append(diag)
        if diag.severity == 'error':
            self.has_error = True

    def error(self, code: str, title: str = None, message: str = None, span: Span = None, help: str = None, **kwargs):
        info = get_diagnostic_info(code)
        title = title or info["title"]
        message = message or info["message"]
        help = help or info["help"]
        if kwargs:
            message = message.format(**kwargs)
        diag = Diagnostic(code=code, severity='error', title=title, message=message, span=span, help=help)
        self.add(diag)
        return diag

    def raise_if_errors(self):
        if self.has_error:
            raise DiagnosticError(self.diagnostics)

def render_terminal(diagnostics: List[Diagnostic], sources: Dict[str, str], use_color: bool = None) -> str:
    if use_color is None:
        use_color = sys.stdout.isatty()
    
    colors = {
        'error': '\033[1;31m', 'warning': '\033[1;33m', 'note': '\033[1;36m',
        'reset': '\033[0m', 'bold': '\033[1m', 'dim': '\033[2m', 'blue': '\033[34m', 'green': '\033[32m',
    }
    
    out = []
    for diag in diagnostics:
        color = colors.get(diag.severity, colors['note'])
        reset, bold, dim, blue, green = colors['reset'], colors['bold'], colors['dim'], colors['blue'], colors['green']
        
        out.append(f"{color}{diag.severity}[{diag.code}]:{reset} {bold}{diag.title}{reset}")
        
        if diag.span:
            out.append(f"  {blue}-->{reset} {diag.span.file}:{diag.span.start_line}:{diag.span.start_col}")
            out.append("")
            
            if diag.span.file in sources:
                source_lines = sources[diag.span.file].split('\n')
                start = max(0, diag.span.start_line - 2)
                end = min(len(source_lines), diag.span.end_line + 2)
                lines = source_lines[start:end]
                line_offset = start
                
                for i, line in enumerate(lines):
                    line_num = line_offset + i + 1
                    out.append(f"{dim}{line_num:4} |{reset} {line}")
                    if line_num == diag.span.start_line:
                        indent = " " * (diag.span.start_col) + "^"
                        out.append(f"     | {dim}{indent}{reset} {color}{diag.message}{reset}")
                out.append("")
            
        if diag.help:
            out.append(f"  {green}help:{reset} {diag.help}")
            out.append("")
            
        out.append(f"  Run `mglc --explain {diag.code}` for a detailed explanation.\n")
        
    return "\n".join(out)

def render_json(diagnostics: List[Diagnostic]) -> str:
    result = []
    for diag in diagnostics:
        d = {
            "code": diag.code, "severity": diag.severity, "title": diag.title,
            "message": diag.message, "help": diag.help, "notes": diag.notes,
        }
        if diag.span:
            d["span"] = {
                "file": diag.span.file, "start_line": diag.span.start_line, "start_col": diag.span.start_col,
                "end_line": diag.span.end_line, "end_col": diag.span.end_col,
            }
        result.append(d)
    return json.dumps({"diagnostics": result}, indent=2)

def explain_code(code: str) -> str:
    info = get_diagnostic_info(code)
    doc_path = f"docs/errors/{code}.md"
    if os.path.exists(doc_path):
        with open(doc_path, 'r') as f:
            return f.read()
    out = [f"{code} — {info['title']}", "", "What happened?", info['message'], "", "How to fix it:", info['help']]
    return "\n".join(out)