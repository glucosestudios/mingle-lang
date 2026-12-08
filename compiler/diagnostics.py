import sys
import json
import os
from dataclasses import dataclass, field
from typing import List, Optional, Dict

@dataclass
class Span:
    file: str
    start_line: int
    start_col: int
    end_line: int = 0
    end_col: int = 0

@dataclass
class Diagnostic:
    code: str
    severity: str
    title: str
    message: str
    span: Optional[Span] = None
    help: Optional[str] = None

class DiagnosticError(Exception):
    def __init__(self, diagnostics: List[Diagnostic]):
        self.diagnostics = diagnostics

DIAGNOSTICS_DB = {
    "E0001": {"title": "Syntax error", "message": "{msg}", "help": "Check syntax rules."},
    "E0002": {"title": "Unknown name", "message": "'{name}' is not declared.", "help": "Declare it or check spelling."},
    "E0003": {"title": "Incomplete type", "message": "Explicit function type required.", "help": "Use types.function((inputs), output)."},
    "E0004": {"title": "Type mismatch", "message": "Expected '{expected}', found '{found}'.", "help": "Check variable types."},
    "E0005": {"title": "Invalid call", "message": "Expected {expected} args, got {found}.", "help": "Check function signature."},
    "E0006": {"title": "Invalid assignment", "message": "Cannot assign to this expression.", "help": "Assign to a local variable."},
    "E0007": {"title": "Unused result", "message": "Value of type '{type}' is ignored.", "help": "Assign it or use it."},
    "E0008": {"title": "Top-level error", "message": "Only declarations allowed here.", "help": "Move code into a function."},
    "E0009": {"title": "Duplicate name", "message": "'{name}' already declared.", "help": "Use a unique name."},
    "E0010": {"title": "No entry point", "message": "Missing std.entry.", "help": "Add 'types.function std.entry = main;'."},
    "E0023": {"title": "Invalid type", "message": "Unsupported type expression.", "help": "Use standard types like types.int."},
}

def get_info(code):
    return DIAGNOSTICS_DB.get(code, {"title": "Error", "message": "Unknown error.", "help": ""})

class Collector:
    def __init__(self):
        self.diags = []
    
    def add(self, code, msg="", span=None, **kwargs):
        info = get_info(code)
        m = info["message"].format(msg=msg, **kwargs) if "{" in info["message"] else info["message"]
        self.diags.append(Diagnostic(code=code, severity="error", title=info["title"], message=m, span=span, help=info["help"]))
        
    def raise_if_errors(self):
        if self.diags:
            raise DiagnosticError(self.diags)

def render(diags, sources, is_json=False):
    if is_json:
        return json.dumps({"diagnostics": [{"code": d.code, "message": d.message, "file": d.span.file if d.span else "", "line": d.span.start_line if d.span else 0} for d in diags]}, indent=2)
    
    out = []
    for d in diags:
        out.append(f"error[{d.code}]: {d.title}")
        if d.span:
            out.append(f"  --> {d.span.file}:{d.span.start_line}:{d.span.start_col}")
            # Find source by basename if exact path fails
            src = sources.get(d.span.file)
            if not src:
                for p, s in sources.items():
                    if os.path.basename(p) == d.span.file:
                        src = s
                        break
            if src:
                lines = src.split('\n')
                idx = d.span.start_line - 1
                if 0 <= idx < len(lines):
                    out.append(f"   |")
                    out.append(f"{d.span.start_line:3} | {lines[idx]}")
                    out.append(f"   | {' ' * (d.span.start_col - 1)}^ {d.message}")
        if d.help:
            out.append(f"  help: {d.help}")
        out.append("")
    return "\n".join(out)

DiagnosticCollector = Collector