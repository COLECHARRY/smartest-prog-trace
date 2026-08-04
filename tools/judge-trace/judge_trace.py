#!/usr/bin/env python3
"""
judge_trace.py — Judge Variable Trace (JVT)

Deterministic backward data-flow recorder for SmarTest V93000 (SMT8)
`IParametricTestDescriptor` judge variables on the efuse write path. For each
`UnisocEfuse.getInstance().setWriteValue(..., <value>, <ptd>)` site in a .java
file, records the value-passing chain from `<value>` back to its roots WITHIN
THAT SINGLE FILE (fully expanding same-file helper methods). It does NOT
evaluate anything — pure recording.

prog-scoped two-phase workflow:
  Phase 1 — reuse tools/prog-dep-tree to resolve <prog> -> suites -> .java files.
  Phase 2 — for the selected suites' .java files, trace judges -> one CSV.

Usage:
  python judge_trace.py <Program.prog> --list-suites
  python judge_trace.py <Program.prog> --suites "SuiteA,SuiteB" [--out DIR] [--stdout]
  python judge_trace.py <Program.prog> --all [--out DIR]
  python judge_trace.py --java <File.java> [--out DIR]      # advanced / unit use

Author: Copilot / Cole.Gao (Advantest)
"""
import argparse
import csv
import io
import json
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from bisect import bisect_right
from datetime import datetime
from pathlib import Path

JVT_VERSION = "0.1.0"
PACKAGE_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_ROOT = PACKAGE_ROOT / "outputFiles"

CSV_COLUMNS = [
    "java_file", "class", "method", "judge_descriptor", "evaluate_line",
    "judged_value_expr", "trace_chain", "root_sources", "depth",
    "low_limit", "high_limit", "limit_source", "source_flow_json",
    "tool_version",
]

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

JAVA_KEYWORDS = {
    "new", "return", "if", "else", "for", "while", "do", "switch", "case", "break",
    "continue", "true", "false", "null", "this", "super", "void", "int", "long",
    "double", "float", "boolean", "char", "byte", "short", "final", "static",
    "public", "private", "protected", "class", "instanceof", "try", "catch",
    "finally", "throw", "throws", "import", "package", "extends", "implements",
    "abstract", "synchronized", "volatile", "transient", "enum", "interface",
}

# Uppercase idents that are genuine JDK / type / enum static references (not value
# variables) — skipped as trace roots. Domain result objects that happen to start
# uppercase (e.g. FreqResult.get(...)) are intentionally NOT here, so they are recorded.
TYPE_DENYLIST = {
    "Double", "Long", "Integer", "Float", "Short", "Byte", "Boolean", "Character",
    "String", "Math", "System", "Arrays", "Collections", "Objects", "BitOrder",
    "Optional", "List", "Map", "Set", "ArrayList", "HashMap", "LinkedList",
    "HashSet", "Vector", "Object", "Number", "Thread", "Exception", "Comparator",
    "Stream", "Files", "Paths", "Pattern", "Matcher", "Class", "StringBuilder",
    "StringBuffer", "Iterable", "Iterator", "Collection", "Deque", "Queue",
    "LinkedHashMap", "LinkedHashSet", "TreeMap", "TreeSet", "ConcurrentHashMap",
    "EnumMap", "EnumSet", "BigDecimal", "BigInteger", "Collectors", "Supplier",
    "Consumer", "Function", "Predicate", "AtomicInteger", "AtomicLong", "LocalDate",
    "LocalDateTime", "Instant", "Duration", "UUID",
}

UNKNOWN_IGNORE_NAMES = {"context", "measurement"}


def _ignore_unknown_ident(name: str) -> bool:
    """Return true for framework handles and Java types that add no data-flow value."""
    lowered = name.lower()
    return (lowered in UNKNOWN_IGNORE_NAMES or lowered.startswith("measurement")
            or name in TYPE_DENYLIST)


def _ignored_unknown_root(root) -> bool:
    return (isinstance(root, str) and root.startswith("UNKNOWN:")
            and _ignore_unknown_ident(root.split(":", 1)[1]))

# ---- root classification patterns ----
TPVAR_RE = re.compile(r"(testProgramVariables|variables\s*\(\s*\))\s*\.\s*get\w+\s*\(")
MEAS_RE = re.compile(
    r"\bmeasurement\b|\.(dcVI|digInOut|getVoltage|getCurrent|vmeas|imeas)\s*\(|"
    r"\bpreserveResults\b|\bIDcVIResults\b|\bIMeasurement\b|\bIDigInOutResults\b")
HW_RE = re.compile(r"[Ee]fuse|readEfuse|importSpec|getSpec|\bregister\b")
LITERAL_RE = re.compile(
    r"(?<![\w.])(0x[0-9A-Fa-f]+[lL]?|\d+\.\d+[fFdD]?|\d+[lLfFdD]?|"
    r"Double\.(NaN|MAX_VALUE|MIN_VALUE)|Long\.(MAX_VALUE|MIN_VALUE))")
CONST_RHS_RE = re.compile(
    r"^\s*(0x[0-9A-Fa-f]+[lL]?|-?\d+\.?\d*[fFdDlL]?|true|false|Double\.\w+|Long\.\w+)\s*$")

METHOD_RE = re.compile(
    r"(?:(?:public|private|protected|static|final|synchronized|abstract|native)\s+)+"
    r"[\w<>\[\].?]+\s+(\w+)\s*\(([^;{}]*)\)\s*\{")
JUDGE_DECL_LINE_RE = re.compile(r"\bIParametricTestDescriptor(?:\.\s*Type)?\b([^;]*);")
CLASS_RE = re.compile(r"(?:public\s+)?(?:final\s+|abstract\s+)?class\s+(\w+)")
FIELD_RE = re.compile(
    r"(?:public|private|protected)\s+(?:static\s+|final\s+|transient\s+|volatile\s+)*"
    r"[\w<>\[\].]+\s+(\w+)\s*[=;]")
CONTROL_RE = re.compile(r"\b(for|if|else\s+if|else)\b")


def _find_assignment(stmt: str):
    """Deterministic linear scan for a top-level assignment in a statement.

    Returns (var, rhs_oneline) or None. Avoids regex backtracking on large
    statements that contain no assignment operator.
    """
    depth, i, n = 0, 0, len(stmt)
    while i < n:
        c = stmt[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and c == "=":
            prev = stmt[i - 1] if i > 0 else ""
            nxt = stmt[i + 1] if i + 1 < n else ""
            if nxt == "=" or prev in "!<>=":
                i += 1
                continue
            if prev in "+-*/&|^%":
                lhs, rhs = stmt[:i - 1], stmt[i + 1:]
            else:
                lhs, rhs = stmt[:i], stmt[i + 1:]
            if "(" in lhs or ")" in lhs:
                return None
            ids = re.findall(r"\w+", lhs)
            return (ids[-1], oneline(rhs)) if ids else None
        i += 1
    return None


def _declaration_type(stmt: str, var: str):
    """Return a simple declared type for `Type var = ...`, else None."""
    assignment = _find_assignment(stmt)
    if assignment is None:
        return None
    lhs = stmt[:stmt.find("=")].strip()
    if lhs.endswith(var):
        prefix = lhs[:-len(var)].strip()
        prefix = re.sub(r"^(?:(?:final|volatile|transient)\s+)+", "", prefix)
        if (prefix and "." not in prefix
                and re.match(r"^[A-Za-z_]\w*(?:\s*<.*>)?(?:\s*\[\s*\])*$", prefix)):
            return oneline(prefix)
    return None


def _declaration_only(stmt: str):
    """Return declaration-only locals as (name, type, exact text) records."""
    text = oneline(stmt)
    match = re.match(
        r"^(?:(?:final|volatile|transient)\s+)*"
        r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?:\s*<[^;=]+>)?(?:\s*\[\s*\])*)"
        r"\s+(.+)$",
        text,
    )
    if not match or "=" in match.group(2):
        return []
    declared_type, declarators = oneline(match.group(1)), match.group(2)
    names = []
    for declarator in split_top_commas(declarators):
        name_match = re.match(
            r"^([A-Za-z_]\w*)\s*(?:\[\s*\])?$", declarator.strip())
        if name_match:
            names.append((name_match.group(1), declared_type, text))
        else:
            return []
    return names


def oneline(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _flow_node(node_id, kind, line, text, parent_id="", uses=None, roots=None):
    return {
        "id": node_id,
        "kind": kind,
        "line": int(line),
        "text": oneline(text),
        "parent_id": parent_id,
        "uses": uses or [],
        "roots": roots or [],
    }


def find_matching_paren(text: str, open_idx: int) -> int:
    """Return index of the ')' matching the '(' at open_idx (or len-1)."""
    depth = 0
    for i in range(open_idx, len(text)):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
    return len(text) - 1


def split_top_commas(s: str) -> list:
    """Split on top-level commas, respecting () [] <>."""
    parts, depth, cur = [], 0, []
    for c in s:
        if c in "([<":
            depth += 1
        elif c in ")]>":
            depth = max(0, depth - 1)
        if c == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    if cur:
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def replace_ident(text: str, ident: str, repl: str) -> str:
    return re.sub(r"(?<![.\w])" + re.escape(ident) + r"(?![\w])", repl, text)


SET_MUTATION_RE = re.compile(r"^\s*(\w+)\s*\.\s*set\s*\(")


def _find_set_mutation(stmt: str):
    """Detect `<ident>.set(..., <value>)` without losing its source syntax.

    MultiSiteLong / MultiSiteDouble are mutable; callers update them via
    `.set(...)` rather than reassignment. The final argument is the assigned
    value (`set(value)` and `set(site, value)`), while the complete call is
    retained for human-readable trace output.
    Returns (var, value_rhs, full_call) or None.
    """
    m = SET_MUTATION_RE.match(stmt)
    if not m:
        return None
    var = m.group(1)
    if var in JAVA_KEYWORDS:
        return None
    paren_start = stmt.index("(", m.start())
    paren_end = find_matching_paren(stmt, paren_start)
    args = split_top_commas(stmt[paren_start + 1:paren_end])
    if not args:
        return None
    rhs = oneline(args[-1])
    full_call = oneline(stmt[m.start():paren_end + 1])
    return (var, rhs, full_call) if rhs else None


def strip_comments(text: str) -> str:
    """Blank out // and /* */ comments, preserving length and newlines."""
    res = list(text)
    i, n, state = 0, len(text), "code"
    while i < n:
        c = text[i]
        nx = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nx == "/":
                res[i] = res[i + 1] = " "
                i += 2
                state = "line"
                continue
            if c == "/" and nx == "*":
                res[i] = res[i + 1] = " "
                i += 2
                state = "block"
                continue
            if c == '"':
                state = "str"
            elif c == "'":
                state = "char"
            i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
            else:
                res[i] = " "
            i += 1
        elif state == "block":
            if c == "*" and nx == "/":
                res[i] = res[i + 1] = " "
                i += 2
                state = "code"
                continue
            if c != "\n":
                res[i] = " "
            i += 1
        elif state == "str":
            if c == "\\":
                i += 2
                continue
            if c == '"':
                state = "code"
            i += 1
        elif state == "char":
            if c == "\\":
                i += 2
                continue
            if c == "'":
                state = "code"
            i += 1
    return "".join(res)


def mask_java_noncode(text: str) -> str:
    """Blank comments and Java literals while preserving offsets/newlines."""
    res = list(text)
    i, n, state = 0, len(text), "code"
    while i < n:
        c = text[i]
        nx = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if text.startswith('"""', i):
                res[i:i + 3] = "   "
                i += 3
                state = "text_block"
            elif c == "/" and nx == "/":
                res[i] = res[i + 1] = " "
                i += 2
                state = "line"
            elif c == "/" and nx == "*":
                res[i] = res[i + 1] = " "
                i += 2
                state = "block"
            elif c == '"':
                res[i] = " "
                i += 1
                state = "string"
            elif c == "'":
                res[i] = " "
                i += 1
                state = "char"
            else:
                i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
            else:
                res[i] = " "
            i += 1
        elif state == "block":
            if c == "*" and nx == "/":
                res[i] = res[i + 1] = " "
                i += 2
                state = "code"
            else:
                if c != "\n":
                    res[i] = " "
                i += 1
        elif state in {"string", "char"}:
            quote = '"' if state == "string" else "'"
            if c == "\\":
                res[i] = " "
                if i + 1 < n and text[i + 1] != "\n":
                    res[i + 1] = " "
                i += 2
            else:
                if c != "\n":
                    res[i] = " "
                i += 1
                if c == quote:
                    state = "code"
        else:  # text_block
            if c == "\\":
                res[i] = " "
                if i + 1 < n and text[i + 1] != "\n":
                    res[i + 1] = " "
                i += 2
            elif text.startswith('"""', i):
                res[i:i + 3] = "   "
                i += 3
                state = "code"
            else:
                if c != "\n":
                    res[i] = " "
                i += 1
    return "".join(res)


class Site:
    __slots__ = (
        "descriptor", "ev_line", "arg", "method", "low", "high", "statement",
        "source_offset",
    )

    def __init__(self, descriptor, ev_line, arg, method, low, high, statement,
                 source_offset):
        self.descriptor = descriptor
        self.ev_line = ev_line
        self.arg = arg
        self.method = method
        self.low = low
        self.high = high
        self.statement = statement
        self.source_offset = source_offset


class JavaAnalysis:
    def __init__(self, src: str):
        self.raw = src
        self.clean = strip_comments(src)
        self.structure_mask = mask_java_noncode(src)
        self.line_starts = [0]
        for i, ch in enumerate(self.clean):
            if ch == "\n":
                self.line_starts.append(i + 1)
        self.judge_names = self._collect_descriptor_symbols()
        m = CLASS_RE.search(self.clean)
        self.class_name = m.group(1) if m else ""
        self._string_free_boundaries()
        self._parse_control_blocks()
        self._parse_methods()
        self._parse_fields()
        self._parse_java_limits()

    # -- helpers --
    def line_of(self, idx: int) -> int:
        return bisect_right(self.line_starts, idx)

    def _string_free_boundaries(self):
        """Positions of ; { } that are not inside string/char literals."""
        self.boundaries = []
        self.braces = []  # (idx, char) for { and }
        for i, c in enumerate(self.structure_mask):
            if c in ";{}":
                self.boundaries.append(i)
                if c in "{}":
                    self.braces.append((i, c))
        self.boundaries.sort()
        self.lexical_scopes = []
        stack = []
        for idx, char in self.braces:
            if char == "{":
                stack.append(idx)
            elif stack:
                self.lexical_scopes.append((stack.pop(), idx))

    def _lexical_scope(self, idx: int):
        scopes = [scope for scope in self.lexical_scopes
                  if scope[0] < idx < scope[1]]
        return max(scopes, key=lambda scope: scope[0], default=(0, len(self.clean)))

    def stmt_start(self, idx: int) -> int:
        pos = bisect_right(self.boundaries, idx - 1) - 1
        return self.boundaries[pos] + 1 if pos >= 0 else 0

    def _match_brace(self, open_idx: int) -> int:
        depth = 0
        for idx, ch in self.braces:
            if idx < open_idx:
                continue
            if ch == "{":
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return idx
        return len(self.clean) - 1

    def _parse_control_blocks(self):
        """Index braced Java branch bodies for source-flow hierarchy."""
        self.control_blocks = []
        for m in CONTROL_RE.finditer(self.structure_mask):
            token = oneline(m.group(1)).lower()
            if token == "else":
                close_paren = m.end() - 1
                body_open = m.end()
                header = "else"
                inside = ""
            else:
                open_paren = m.end()
                while (open_paren < len(self.structure_mask)
                       and self.structure_mask[open_paren].isspace()):
                    open_paren += 1
                if (open_paren >= len(self.structure_mask)
                        or self.structure_mask[open_paren] != "("):
                    continue
                close_paren = find_matching_paren(self.structure_mask, open_paren)
                body_open = close_paren + 1
                header = oneline(self.clean[m.start():close_paren + 1])
                inside = self.clean[open_paren + 1:close_paren]
            while (body_open < len(self.structure_mask)
                   and self.structure_mask[body_open].isspace()):
                body_open += 1
            if (body_open >= len(self.structure_mask)
                    or self.structure_mask[body_open] != "{"):
                continue
            kind = {
                "for": "FOR",
                "if": "IF",
                "else if": "ELSE_IF",
                "else": "ELSE",
            }[token]
            self.control_blocks.append({
                "kind": kind,
                "start": m.start(),
                "open": body_open,
                "close": self._match_brace(body_open),
                "header": header,
                "inside": inside,
                "line": self.line_of(m.start()),
            })
        self.control_blocks.sort(key=lambda block: block["start"])

    def _enclosing_controls(self, idx: int):
        blocks = [b for b in self.control_blocks if b["open"] < idx < b["close"]]
        blocks.sort(key=lambda b: b["open"])
        return blocks

    def _parse_methods(self):
        self.methods = {}  # name -> dict(open, close, params, returns, locals)
        self.method_overloads = {}  # name -> declarations in source order
        self.method_declarations = []
        self.method_ranges = []  # (open, close, name)
        for m in METHOD_RE.finditer(self.clean):
            name = m.group(1)
            param_names = []
            param_types = []
            for p in split_top_commas(m.group(2)):
                toks = re.findall(r"\w+", p)
                if toks:
                    param_names.append(toks[-1])
                    type_text = p[:p.rfind(toks[-1])].strip()
                    type_text = re.sub(r"^(?:final\s+)+", "", type_text)
                    param_types.append(oneline(type_text))
            open_idx = m.end() - 1
            close_idx = self._match_brace(open_idx)
            body = self.clean[open_idx + 1:close_idx]
            returns = []
            return_sites = []
            for return_match in re.finditer(r"\breturn\s+([^;]+);", body):
                return_expr = oneline(return_match.group(1))
                return_offset = open_idx + 1 + return_match.start()
                returns.append(return_expr)
                return_sites.append(
                    (self.line_of(return_offset), return_expr, return_offset))
            locals_map = self._collect_assignments(open_idx + 1, close_idx)
            method_info = {
                "name": name,
                "open": open_idx, "close": close_idx, "params": param_names,
                "param_types": param_types,
                "returns": returns, "return_sites": return_sites, "locals": locals_map,
            }
            self.method_declarations.append(method_info)
            self.method_overloads.setdefault(name, []).append(method_info)
            self.methods.setdefault(name, method_info)
            self.method_ranges.append((open_idx, close_idx, name))

    @staticmethod
    def _simple_type(type_text):
        if not type_text:
            return None
        text = re.sub(r"<.*>", "", type_text).replace("[]", "").strip()
        return text.rsplit(".", 1)[-1]

    def _visible_symbol(self, name, use_offset, method_info):
        definitions = method_info.get("locals", {}).get(name, []) if method_info else []
        visible = [definition for definition in definitions
                   if definition[4] < use_offset
                   and definition[6] < use_offset < definition[7]
                   and definition[5] is not None]
        if not visible:
            return None
        declarations = [definition for definition in visible if definition[9]]
        if not declarations:
            return None
        declaration = max(declarations, key=lambda definition: (definition[6], definition[4]))
        return declaration[5]

    def _infer_expr_type(self, expr, use_offset, method_info, parameter_bindings=None,
                         seen=None):
        work = oneline(expr)
        new_match = re.match(r"^new\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\(", work)
        if new_match:
            return self._simple_type(new_match.group(1))
        if re.match(r"^-?\d+[lL]$", work):
            return "long"
        if re.match(r"^-?\d+$", work):
            return "int"
        if re.match(r"^-?(?:\d+\.\d*|\d*\.\d+)(?:[dD])?$", work):
            return "double"
        if re.match(r"^-?(?:\d+\.\d*|\d*\.\d+)[fF]$", work):
            return "float"
        if work in {"true", "false"}:
            return "boolean"
        if re.match(r"^[A-Za-z_]\w*$", work):
            if parameter_bindings and work in parameter_bindings:
                if seen is None:
                    seen = set()
                if work in seen:
                    return None
                binding = parameter_bindings[work]
                return self._infer_expr_type(
                    binding[0], binding[1], binding[6], binding[5], seen | {work})
            symbol = self._visible_symbol(work, use_offset, method_info)
            if symbol is not None:
                for definition in method_info["locals"].get(work, []):
                    if definition[5] == symbol and definition[9]:
                        return self._simple_type(definition[8])
            if method_info and work in method_info.get("params", []):
                index = method_info["params"].index(work)
                return self._simple_type(method_info["param_types"][index])
            if work in self.in_field_types:
                return self._simple_type(self.in_field_types[work])
        return None

    def _select_method(self, name, args=None, caller_offset=None, caller_method_info=None,
                       parameter_bindings=None, argument_count=None):
        """Select an overload only when arity/type information proves one target."""
        overloads = self.method_overloads.get(name, [])
        if args is not None:
            argument_count = len(args)
        if argument_count is not None:
            compatible = [
                declaration for declaration in overloads
                if len(declaration["params"]) == argument_count
            ]
        else:
            compatible = list(overloads)
        if len(compatible) <= 1:
            return compatible[0] if compatible else None
        if args is None or caller_offset is None:
            return None
        inferred = [self._infer_expr_type(
            argument, caller_offset, caller_method_info, parameter_bindings)
            for argument in args]
        proven = []
        for declaration in compatible:
            parameter_types = [self._simple_type(t) for t in declaration["param_types"]]
            if all(actual is not None and actual == expected
                   for actual, expected in zip(inferred, parameter_types)):
                proven.append(declaration)
        return proven[0] if len(proven) == 1 else None

    def _collect_assignments(self, start: int, end: int) -> dict:
        """Collect definitions and bind writes to lexical declaration symbols.

        Records both `var = expr` and `var.set(expr)` mutations so that
        mutable MultiSiteLong / MultiSiteDouble objects whose value is updated
        via .set() are correctly traced instead of stopping at the `new ...`
        initialisation.
        """
        result = {}
        raw = []
        bpos = bisect_right(self.boundaries, start)
        prev = start
        while bpos < len(self.boundaries) and self.boundaries[bpos] <= end:
            b = self.boundaries[bpos]
            if self.clean[b] == ";":
                stmt = self.clean[prev:b]
                statement_offset = prev + len(stmt) - len(stmt.lstrip())
                statement_line = self.line_of(statement_offset)
                res = _find_assignment(stmt)
                if res:
                    var, rhs = res
                    if var not in JAVA_KEYWORDS and rhs:
                        display = f"{var} = {rhs}"
                        declared_type = _declaration_type(stmt, var)
                        raw.append((var, statement_line, rhs, display, statement_offset,
                                    declared_type, declared_type is not None))
                else:
                    mutation = _find_set_mutation(stmt)
                    if mutation:
                        var, rhs, display = mutation
                        raw.append((var, statement_line, rhs, display, statement_offset,
                                    None, False))
                    else:
                        for var, declared_type, display in _declaration_only(stmt):
                            raw.append((
                                var, statement_line, "", display, statement_offset,
                                declared_type, True))
            prev = b + 1
            bpos += 1

        # A classic for-loop initializer is also a value source. Enhanced-for
        # variables are sourced from the iterable expression.
        for ctl in self.control_blocks:
            if ctl["kind"] != "FOR" or not (start <= ctl["start"] < end):
                continue
            inside = ctl["inside"]
            if ";" in inside:
                init = inside.split(";", 1)[0]
                loop_def = _find_assignment(init)
                if loop_def:
                    var, rhs = loop_def
                    outer = self._enclosing_controls(ctl["start"])
                    declared_type = _declaration_type(init, var)
                    raw.append((var, ctl["line"], rhs, ctl["header"], ctl["start"],
                                declared_type, declared_type is not None))
            elif ":" in inside:
                lhs, rhs = inside.split(":", 1)
                ids = re.findall(r"\w+", lhs)
                if ids:
                    var = ids[-1]
                    type_text = oneline(lhs[:lhs.rfind(var)])
                    raw.append((var, ctl["line"], oneline(rhs), ctl["header"],
                                ctl["start"], type_text, True))

        declarations = {}
        for var, line, rhs, display, offset, declared_type, is_declaration in sorted(
                raw, key=lambda item: item[4]):
            scope_open, scope_close = self._lexical_scope(offset)
            symbol_id = None
            if is_declaration:
                symbol_id = f"{scope_open}:{var}:{offset}"
                declarations.setdefault(var, []).append(
                    (scope_open, scope_close, offset, symbol_id))
            else:
                visible = [declaration for declaration in declarations.get(var, [])
                           if declaration[0] < offset < declaration[1]]
                if visible:
                    declaration = max(visible, key=lambda item: (item[0], item[2]))
                    scope_open, scope_close, _declaration_offset, symbol_id = declaration
            result.setdefault(var, []).append((
                line, rhs, display, self._enclosing_controls(offset), offset,
                symbol_id, scope_open, scope_close, declared_type, is_declaration))

        for defs in result.values():
            defs.sort(key=lambda item: (item[0], item[4]))
        return result

    def _parse_fields(self):
        self.fields = set()
        self.in_fields = set()
        self.in_field_types = {}
        for m in FIELD_RE.finditer(self.clean):
            idx = m.start()
            if any(o < idx < c for o, c, _ in self.method_ranges):
                continue  # a local, not a field
            self.fields.add(m.group(1))
        for m in re.finditer(r"@In\b", self.clean):
            tail = self.clean[m.end():m.end() + 200]
            fm = re.search(r"\b([A-Za-z_]\w*(?:\s*<[^;=]+>)?)\s+(\w+)\s*[=;]", tail)
            if fm:
                self.in_fields.add(fm.group(2))
                self.in_field_types[fm.group(2)] = fm.group(1)
        self.fields |= self.in_fields

    def _collect_descriptor_symbols(self):
        """Collect symbols declared with IParametricTestDescriptor type.

        Supports common Java forms, including comma-separated declarations:
          IParametricTestDescriptor a;
          IParametricTestDescriptor a, b, c;
          IParametricTestDescriptor a = ..., b = ...;
        """
        out = set()
        for m in JUDGE_DECL_LINE_RE.finditer(self.clean):
            decl = m.group(1)
            for part in split_top_commas(decl):
                p = part.strip()
                if not p:
                    continue
                p = p.split("=", 1)[0].strip()
                p = re.sub(r"\[\s*\]", "", p)
                toks = re.findall(r"\w+", p)
                if toks:
                    out.add(toks[-1])
        return out

    def _parse_java_limits(self):
        """Collect judge limits set anywhere in the file via `<judge>.setLowLimit/High(...)`.

        Handles limits chained on the evaluate statement AND on separate statements.
        `Double.NaN` (an intentionally ignored limit) is skipped. Non-numeric values
        (e.g. efuse expressions) are recorded verbatim — complete recording.
        """
        self.java_limits = {}  # judge -> {"low": str, "high": str}
        for m in re.finditer(r"\.set(Low|High)Limit\s*\(", self.clean):
            which = "low" if m.group(1) == "Low" else "high"
            open_idx = self.clean.index("(", m.start())
            close = find_matching_paren(self.clean, open_idx)
            val = oneline(self.clean[open_idx + 1:close])
            recv = self.clean[self.stmt_start(m.start()):m.start()]
            judge = None
            for jm in re.finditer(r"\b(\w+)\b", recv):
                if jm.group(1) in self.judge_names:
                    judge = jm.group(1)
            if not judge or not val or val == "Double.NaN":
                continue
            self.java_limits.setdefault(judge, {"low": "", "high": ""})[which] = val

    def enclosing_method(self, idx: int) -> str:
        method_info = self._enclosing_method_info(idx)
        return method_info["name"] if method_info else ""

    def _enclosing_method_info(self, idx: int):
        candidates = [
            method_info for method_info in self.method_declarations
            if method_info["open"] < idx < method_info["close"]
        ]
        return min(
            candidates,
            key=lambda method_info: method_info["close"] - method_info["open"],
            default=None,
        )

    def _descriptor_name_from_expr(self, expr: str) -> str:
        """Return a stable descriptor name from the ptd argument expression.

        Examples:
        - "ptd_ABC" -> ptd_ABC
        - "ptdCollection.get(k).ptd_IP" -> ptd_IP
        - "ptds[0]" -> ptds
        """
        ids = re.findall(r"\b([A-Za-z_]\w*)\b", expr)
        if not ids:
            return expr
        # Prefer any declared judge variable present in this expression.
        for name in reversed(ids):
            if name in self.judge_names:
                return name
        return ids[-1]

    # -- efuse setWriteValue sites --
    def evaluate_sites(self):
        """Return trace sites scoped to UnisocEfuse.setWriteValue(..., ptd).

        User requirement: do NOT trace all ptd evaluates; only ptds involved in
        efuse write-code programming path.
        """
        sites = []
        for m in re.finditer(
                r"UnisocEfuse\s*\.\s*getInstance\s*\(\s*\)\s*\.\s*setWriteValue\s*\(",
                self.clean):
            ev_idx = m.start()
            open_idx = m.end() - 1
            close_idx = find_matching_paren(self.clean, open_idx)
            args = split_top_commas(self.clean[open_idx + 1:close_idx])
            # Only overloads that carry an explicit ptd are in scope.
            if len(args) < 4:
                continue
            value_expr = oneline(args[-2])
            ptd_expr = oneline(args[-1])
            judge = self._descriptor_name_from_expr(ptd_expr)
            jl = self.java_limits.get(judge, {})
            sites.append(Site(judge, self.line_of(ev_idx), value_expr,
                              self.enclosing_method(ev_idx) or "?",
                              jl.get("low", ""), jl.get("high", ""),
                              oneline(self.clean[ev_idx:close_idx + 1]), ev_idx))
        return sites

    # -- backward trace --
    def _resolve_local(self, ident, use_line, method, use_offset=None,
                       method_info=None):
        info = method_info or self.methods.get(method, {})
        candidates = [
            definition
            for definition in info.get("locals", {}).get(ident, [])
            if definition[0] <= use_line
        ]
        if use_offset is not None and method_info is not None:
            symbol_id = self._visible_symbol(ident, use_offset, method_info)
            candidates = [
                definition for definition in candidates
                if definition[4] < use_offset and definition[5] == symbol_id
                and definition[6] < use_offset < definition[7]
            ] if symbol_id is not None else []
        if not candidates and method_info is None:
            # Legacy fallback for setup writing a local read in execute.
            for mname, info in self.methods.items():
                candidates.extend(info["locals"].get(ident, []))
        if not candidates:
            return []
        # Complete history is intentional: start at the last write visible at
        # the use site and continue backward through every write to the first
        # declaration/initialisation, regardless of branch type.
        return sorted(
            candidates, key=lambda definition: (definition[0], definition[4]), reverse=True)

    def _root_of_rhs(self, rhs):
        if TPVAR_RE.search(rhs):
            return "TPVAR"
        if MEAS_RE.search(rhs):
            return "MEAS"
        if HW_RE.search(rhs):
            return "HW"
        if CONST_RHS_RE.match(rhs):
            return "CONST"
        return None

    def _base_idents(self, work):
        out = []
        for m in re.finditer(r'(?<![.\w"])([A-Za-z_]\w*)', work):
            ident = m.group(1)
            after = work[m.end():]
            if re.match(r"\s*\(", after):
                continue  # method/helper call name
            if ident in JAVA_KEYWORDS:
                continue
            if ident in TYPE_DENYLIST:
                continue  # genuine JDK/common-library type reference
            out.append(ident)
        return list(dict.fromkeys(out))

    def build_source_flow(self, expr: str, use_line: int = None, method: str = None,
                          descriptor: str = None, site: Site = None,
                          source_offset: int = None) -> dict:
        """Build source flow through the public expression interface.

        Internal callers pass ``site`` to retain the exact statement and source
        offset when multiple writes share a line. The legacy one-Site form is
        accepted for compatibility with callers created during Task 1.
        """
        if isinstance(expr, Site):
            site = expr
            expr, use_line, method, descriptor = (
                site.arg, site.ev_line, site.method, site.descriptor)
        if site is None:
            candidates = [
                candidate for candidate in self.evaluate_sites()
                if candidate.arg == expr
                and candidate.ev_line == use_line
                and candidate.method == method
                and candidate.descriptor == descriptor
                and (source_offset is None
                     or candidate.source_offset == source_offset)
            ]
            if not candidates:
                raise ValueError("source-flow site not found")
            site = candidates[0]

        records = []
        helpers = []
        seen_definitions = set()
        seen_helpers = set()
        source_sequence = [0]
        site_method_info = self._enclosing_method_info(site.source_offset)

        def append_node(target, prefix, kind, line, text, source_offset):
            source_sequence[0] += 1
            node = _flow_node(f"{prefix}{source_sequence[0]}", kind, line, text)
            target.append(
                (int(line), int(source_offset), 1 if kind == "WRITE" else 0,
                 source_sequence[0], node))
            return node

        def attach_control_nodes(target):
            """Add unique enclosing controls and bind each source node to its parent."""
            controls_by_start = {}
            controls_at_start = {
                control["start"]: control for control in self.control_blocks}
            for index, record in enumerate(target):
                line, source_offset, kind_order, sequence, node = record
                control = controls_at_start.get(source_offset)
                if control and node["text"] == control["header"]:
                    node["id"] = f"c{control['start']}"
                    node["kind"] = control["kind"]
                    controls_by_start[control["start"]] = node
                    target[index] = (line, source_offset, 0, sequence, node)
            original = list(target)
            for _line, source_offset, _kind_order, _sequence, node in original:
                enclosing = self._enclosing_controls(source_offset)
                parent_id = ""
                for control in enclosing:
                    control_node = controls_by_start.get(control["start"])
                    if control_node is None:
                        source_sequence[0] += 1
                        control_node = _flow_node(
                            f"c{control['start']}", control["kind"], control["line"],
                            control["header"], parent_id=parent_id)
                        controls_by_start[control["start"]] = control_node
                        target.append((
                            control["line"], control["start"], 0,
                            source_sequence[0], control_node))
                    elif not control_node["parent_id"]:
                        control_node["parent_id"] = parent_id
                    parent_id = control_node["id"]
                node["parent_id"] = parent_id
            target.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

        def add_unique(items, item):
            if _ignored_unknown_root(item):
                return
            if item not in items:
                items.append(item)

        def visible_definitions(name, use_offset, current_method, method_info=None):
            found = []
            current_info = method_info or self.methods.get(current_method, {})
            symbol_id = self._visible_symbol(name, use_offset, current_info)
            if symbol_id is None:
                return found
            local_defs = current_info.get("locals", {}).get(name, [])
            for definition in local_defs:
                if (definition[4] < use_offset and definition[5] == symbol_id
                        and definition[6] < use_offset < definition[7]):
                    found.append((current_method, definition))
            return found

        def direct_roots(work):
            roots = []
            for root, regex in (("TPVAR", TPVAR_RE), ("MEAS", MEAS_RE), ("HW", HW_RE)):
                if regex.search(work):
                    add_unique(roots, root)
            if LITERAL_RE.search(work):
                add_unique(roots, "CONST")
            return roots

        def collect_helper(helper_name, args, caller_offset, caller_method,
                           caller_records, caller_seen, caller_bindings, helper_stack,
                           caller_method_info):
            helper_info = self._select_method(
                helper_name, args=args, caller_offset=caller_offset,
                caller_method_info=caller_method_info,
                parameter_bindings=caller_bindings)
            if helper_info is None:
                return []
            return_sites = helper_info.get("return_sites", [])
            inlined = self.inline_helper(
                helper_name, args, set(), 0, 50, helper_info=helper_info)
            helper_key = (
                helper_name, helper_info["open"], caller_method, int(caller_offset),
                tuple(oneline(arg) for arg in args))
            if helper_key in seen_helpers:
                return direct_roots(inlined)
            seen_helpers.add(helper_key)

            helper_records = []
            helper_seen = set()
            helper = {
                "name": helper_name,
                "call_line": self.line_of(caller_offset),
                "expression": oneline(inlined),
                "nodes": [],
            }
            helpers.append(helper)
            if not return_sites:
                return direct_roots(inlined)

            parameter_bindings = {
                parameter: (
                    argument, caller_offset, caller_method, caller_records,
                    caller_seen, caller_bindings, caller_method_info)
                for parameter, argument in zip(helper_info["params"], args)
            }
            all_roots = []
            for return_line, return_expr, return_offset in return_sites:
                return_node = append_node(
                    helper_records, "h", "RETURN", return_line,
                    f"return {return_expr}", return_offset)
                roots = collect(
                    return_expr, return_offset, helper_name, return_node,
                    helper_records, helper_seen, helper_stack | {helper_name},
                    parameter_bindings, helper_info)
                for root in roots:
                    add_unique(return_node["roots"], root)
                    add_unique(all_roots, root)
            attach_control_nodes(helper_records)
            helper["nodes"] = [
                node for _line, _offset, _kind_order, _sequence, node in helper_records]
            return all_roots

        def collect(work, use_offset, current_method, owner, target_records,
                    target_seen, helper_stack=frozenset(), parameter_bindings=None,
                    method_info=None):
            aggregate_roots = direct_roots(work)
            remaining = work

            call_matches = []
            for match in re.finditer(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", remaining):
                helper_name = match.group(1)
                if helper_name in JAVA_KEYWORDS or helper_name in TYPE_DENYLIST:
                    continue
                if re.search(r"\bnew\s*$", remaining[:match.start()]):
                    continue
                open_idx = remaining.index("(", match.start())
                close_idx = find_matching_paren(remaining, open_idx)
                if any(start < match.start() < close for start, close, _name in call_matches):
                    continue
                call_matches.append((match.start(), close_idx, helper_name))
            for call_start, close_idx, helper_name in reversed(call_matches):
                    open_idx = remaining.index("(", call_start)
                    args = split_top_commas(remaining[open_idx + 1:close_idx])
                    helper_info = self._select_method(
                        helper_name, args=args, caller_offset=use_offset,
                        caller_method_info=method_info,
                        parameter_bindings=parameter_bindings)
                    if helper_info is None or helper_name in helper_stack:
                        add_unique(aggregate_roots, f"CALL:{helper_name}")
                        for argument in args:
                            for root in collect(
                                    argument, use_offset, current_method, owner,
                                    target_records, target_seen, helper_stack,
                                    parameter_bindings, method_info):
                                add_unique(aggregate_roots, root)
                    else:
                        nested_roots = collect_helper(
                            helper_name, args, use_offset, current_method,
                            target_records, target_seen, parameter_bindings, helper_stack,
                            method_info)
                        for root in nested_roots:
                            add_unique(aggregate_roots, root)
                    remaining = (
                        remaining[:call_start] +
                        " " * (close_idx - call_start + 1) +
                        remaining[close_idx + 1:])

            for name in self._base_idents(remaining):
                if name in self.in_fields:
                    add_unique(aggregate_roots, f"IN:{name}")
                    continue
                definitions = visible_definitions(
                    name, use_offset, current_method, method_info)
                if definitions:
                    for definition_method, definition in definitions:
                        (definition_line, rhs, display, _controls, definition_offset,
                         symbol_id, _scope_open, _scope_close, _declared_type,
                         _is_declaration) = definition
                        use = {"name": name, "line": int(definition_line)}
                        add_unique(owner["uses"], use)
                        key = (
                            definition_method, symbol_id, definition_line, display)
                        if key in target_seen:
                            continue
                        target_seen.add(key)
                        definition_node = append_node(
                            target_records, "n" if target_records is records else "h",
                            "ASSIGN", definition_line, display, definition_offset)
                        roots = collect(
                            rhs, definition_offset, definition_method, definition_node,
                            target_records, target_seen, helper_stack, parameter_bindings,
                            method_info)
                        for root in roots:
                            add_unique(definition_node["roots"], root)
                            add_unique(aggregate_roots, root)
                elif parameter_bindings and name in parameter_bindings:
                    (argument, caller_offset, caller_method, caller_records,
                     caller_seen, caller_bindings,
                     caller_method_info) = parameter_bindings[name]
                    roots = collect(
                        argument, caller_offset, caller_method, owner,
                        caller_records, caller_seen, helper_stack, caller_bindings,
                        caller_method_info)
                    for root in roots:
                        add_unique(aggregate_roots, root)
                elif name in self.fields:
                    add_unique(aggregate_roots, f"FIELD:{name}")
                elif not _ignore_unknown_ident(name):
                    add_unique(aggregate_roots, f"UNKNOWN:{name}")
            return aggregate_roots

        final_node = append_node(
            records, "n", "WRITE", site.ev_line, site.statement, site.source_offset)
        for root in collect(
                site.arg, site.source_offset, site.method, final_node,
            records, seen_definitions, method_info=site_method_info):
            add_unique(final_node["roots"], root)
        attach_control_nodes(records)
        helpers.sort(key=lambda helper: (helper["call_line"], helper["name"]))
        return {
            "version": 1,
            "nodes": [node for _line, _offset, _kind_order, _sequence, node in records],
            "helpers": helpers,
        }

    def inline_helper(self, name, arglist, visited, depth, max_depth,
                      helper_info=None, substitute_parameters=True):
        if depth > max_depth or ("H", name) in visited:
            return f"CALL_{name}"
        h = helper_info
        if h is None:
            return f"CALL_{name}"
        ret = h["returns"][0] if h["returns"] else ""
        for _ in range(20):
            changed = False
            for lv, defs in h["locals"].items():
                value_defs = [definition for definition in defs if definition[1]]
                if value_defs:
                    new = replace_ident(ret, lv, f"({value_defs[-1][1]})")
                    if new != ret:
                        ret, changed = new, True
            if not changed:
                break
        if substitute_parameters:
            for p, a in zip(h["params"], arglist):
                ret = replace_ident(ret, p, f"({a.strip()})")
        return ret if ret.strip() else f"CALL_{name}"

    def trace_expr(self, expr, use_line, method, depth, chain, roots, visited,
                   max_depth, maxd, use_offset=None, method_info=None,
                   parameter_bindings=None):
        maxd[0] = max(maxd[0], depth)
        indent = "  " * depth
        if depth > max_depth:
            chain.append(indent + "... [max-depth]")
            return
        work = expr
        # 1) same-file helper calls -> inline & recurse, then blank the span
        for name in self.methods:
            for hm in list(re.finditer(r"(?<![.\w])" + re.escape(name) + r"\s*\(", work)):
                open_idx = work.index("(", hm.start())
                close = find_matching_paren(work, open_idx)
                arglist = split_top_commas(work[open_idx + 1:close])
                helper_info = self._select_method(
                    name, args=arglist, caller_offset=use_offset,
                    caller_method_info=method_info,
                    parameter_bindings=parameter_bindings)
                inlined = self.inline_helper(
                    name, arglist, visited, depth, max_depth,
                    helper_info=helper_info)
                if inlined == f"CALL_{name}":
                    chain.append(f"{indent}{name} -> ROOT CALL")
                    roots.append(f"CALL:{name}")
                    for argument in arglist:
                        self.trace_expr(argument, use_line, method, depth + 1,
                                        chain, roots, visited, max_depth, maxd,
                                        use_offset, method_info, parameter_bindings)
                else:
                    chain.append(f"{indent}-> into {name}(...) = {oneline(inlined)}")
                    template = self.inline_helper(
                        name, arglist, visited, depth, max_depth,
                        helper_info=helper_info, substitute_parameters=False)
                    return_sites = helper_info.get("return_sites", [])
                    return_line, _return_expr, return_offset = (
                        return_sites[0] if return_sites
                        else (use_line, template, helper_info["open"] + 1))
                    helper_bindings = {
                        parameter: (
                            argument, use_offset, method, None, None,
                            parameter_bindings, method_info)
                        for parameter, argument in zip(helper_info["params"], arglist)
                    }
                    self.trace_expr(
                        template, return_line, name, depth + 1, chain, roots,
                        visited | {("H", name)}, max_depth, maxd, return_offset,
                        helper_info, helper_bindings)
                work = work[:hm.start()] + " " * (close - hm.start() + 1) + work[close + 1:]
        # Calls without a proven same-file helper target remain explicit roots;
        # their arguments still participate in the dependency closure.
        unresolved_calls = []
        for call in re.finditer(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", work):
            name = call.group(1)
            if name in JAVA_KEYWORDS or name in TYPE_DENYLIST:
                continue
            if re.search(r"\bnew\s*$", work[:call.start()]):
                continue
            open_idx = work.index("(", call.start())
            close = find_matching_paren(work, open_idx)
            if any(start < call.start() < end for start, end, _name in unresolved_calls):
                continue
            unresolved_calls.append((call.start(), close, name))
        for start, close, name in reversed(unresolved_calls):
            open_idx = work.index("(", start)
            arguments = split_top_commas(work[open_idx + 1:close])
            chain.append(f"{indent}{name} -> ROOT CALL")
            roots.append(f"CALL:{name}")
            for argument in arguments:
                self.trace_expr(argument, use_line, method, depth + 1,
                                chain, roots, visited, max_depth, maxd,
                                use_offset, method_info, parameter_bindings)
            work = work[:start] + " " * (close - start + 1) + work[close + 1:]
        # 2) direct external root patterns in this expression
        for rt, rx in (("TPVAR", TPVAR_RE), ("MEAS", MEAS_RE), ("HW", HW_RE)):
            if rx.search(work):
                sig = oneline(work)[:60]
                chain.append(f"{indent}[{rt}] {sig}")
                roots.append(rt)
        # 3) constant literals
        if LITERAL_RE.search(work):
            roots.append("CONST")
        # 4) base identifiers
        for ident in self._base_idents(work):
            if ("HISTORY", ident) in visited:
                chain.append(f"{indent}{ident} -> previous value listed in definition history")
                continue
            if ident in self.in_fields:
                chain.append(f"{indent}{ident} -> ROOT IN")
                roots.append(f"IN:{ident}")
                continue
            if parameter_bindings and ident in parameter_bindings:
                (argument, caller_offset, caller_method, _caller_records,
                 _caller_seen, caller_bindings,
                 caller_method_info) = parameter_bindings[ident]
                self.trace_expr(
                    argument, self.line_of(caller_offset), caller_method, depth + 1,
                    chain, roots, visited, max_depth, maxd, caller_offset,
                    caller_method_info, caller_bindings)
                continue
            assignments = self._resolve_local(
                ident, use_line, method, use_offset, method_info)
            if assignments:
                definition_indent = indent
                if len(assignments) > 1:
                    chain.append(
                        f"{indent}{ident} -> {len(assignments)} definitions (latest -> first)")
                    definition_indent += "  "
                for (line, rhs, display, controls, _source_offset, _symbol_id,
                     _scope_open, _scope_close, _declared_type,
                     _is_declaration) in assignments:
                    definition_key = ("V", ident, line, display)
                    rt = self._root_of_rhs(rhs)
                    if rt:
                        chain.append(
                            f"{definition_indent}{display}  @L{line} -> ROOT {rt}")
                        for control in controls:
                            chain.append(
                                f"{definition_indent}  [{control['kind']}] "
                                f"{control['header']}  @L{control['line']}")
                        roots.append(f"{rt}:{ident}")
                    elif definition_key in visited:
                        chain.append(f"{definition_indent}{display}  @L{line} [cycle]")
                    else:
                        chain.append(f"{definition_indent}{display}  @L{line}")
                        for control in controls:
                            chain.append(
                                f"{definition_indent}  [{control['kind']}] "
                                f"{control['header']}  @L{control['line']}")
                        self.trace_expr(
                            rhs, line, method, depth + 1, chain, roots,
                            visited | {definition_key, ("HISTORY", ident)}, max_depth,
                            maxd, _source_offset, method_info, parameter_bindings)
            elif ident in self.fields:
                chain.append(f"{indent}{ident} -> ROOT FIELD")
                roots.append(f"FIELD:{ident}")
            elif not _ignore_unknown_ident(ident):
                chain.append(f"{indent}{ident} -> ROOT UNKNOWN")
                roots.append(f"UNKNOWN:{ident}")


def trace_java_file(path, max_depth: int = 50, ods_limits=None) -> list:
    path = Path(path)
    ana = JavaAnalysis(path.read_text(encoding="utf-8", errors="replace"))
    rows = []
    for site in ana.evaluate_sites():
        chain = [f"UnisocEfuse.setWriteValue(..., {site.descriptor}) value={site.arg}"]
        roots, maxd = [], [1]
        site_method_info = ana._enclosing_method_info(site.source_offset)
        ana.trace_expr(
            site.arg, site.ev_line, site.method, 1, chain, roots, set(),
            max_depth, maxd, site.source_offset, site_method_info)
        source_flow = ana.build_source_flow(
            site.arg, site.ev_line, site.method, site.descriptor, site=site)
        for node in source_flow["nodes"]:
            roots.extend(root for root in node["roots"] if root not in roots)
        for helper in source_flow["helpers"]:
            for node in helper["nodes"]:
                roots.extend(root for root in node["roots"] if root not in roots)
        roots = [root for root in roots if not _ignored_unknown_root(root)]
        if not roots:
            # complete-recording safety net: never leave a judged value unrecorded
            roots.append("UNKNOWN")
            chain.append("  (no traceable identifier — recorded as UNKNOWN)")
        low, high = site.low, site.high
        source = "java" if (low or high) else ""
        if not (low or high) and ods_limits and site.descriptor in ods_limits:
            vals = ods_limits[site.descriptor]
            if len(vals) == 1:
                low, high = next(iter(vals))
                source = "ods"
            else:
                # same descriptor name maps to multiple limit rows (needs suite
                # context to disambiguate) — marked, not guessed.
                source = f"ods-ambiguous({len(vals)})"
        rows.append({
            "java_file": str(path),
            "class": ana.class_name,
            "method": site.method,
            "judge_descriptor": site.descriptor,
            "evaluate_line": str(site.ev_line),
            "judged_value_expr": site.arg,
            "trace_chain": "\n".join(chain),
            "root_sources": ", ".join(dict.fromkeys(roots)),
            "depth": str(maxd[0]),
            "low_limit": low,
            "high_limit": high,
            "limit_source": source,
            "source_flow_json": json.dumps(source_flow, ensure_ascii=False),
            "tool_version": JVT_VERSION,
        })
    return rows


# ---------------------------------------------------------------------------
# Phase 1 — reuse prog-dep-tree to resolve <prog> -> suites -> .java
# ---------------------------------------------------------------------------
def build_suite_map(prog_path: Path, project_root_override=None):
    """Phase 1: run prog-dep-tree as an isolated subprocess and read its saved JSON.

    Run as a subprocess (not an import) so prog_dep_tree's own win32 stdout wrapping
    cannot double-wrap this tool's stdout buffer.
    """
    tool = Path(__file__).resolve().parent.parent / "prog-dep-tree" / "prog_dep_tree.py"
    out_json = OUTPUT_ROOT / "judge-trace" / "_scratch" / f"{prog_path.stem}_deptree.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(tool), str(prog_path), "--json", "--output", str(out_json)]
    if project_root_override:
        cmd += ["--project-root", project_root_override]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if not out_json.exists():
        raise RuntimeError(f"prog-dep-tree failed:\n{(proc.stderr or '')[-500:]}")
    data = json.loads(out_json.read_text(encoding="utf-8", errors="replace"))
    root = Path(data.get("project_root") or prog_path.parent)
    suites = []  # (ref, java_abs_or_None, status)

    def walk(node):
        for it in node.get("ordered_items", []):
            if it.get("type") == "suite":
                jp = it.get("file") or it.get("java_path")
                suites.append((it["ref"], (root / jp) if jp else None,
                               it.get("status") or it.get("java_status") or ""))
            elif it.get("type") == "flow":
                walk(it.get("node", {}))

    for tf in data.get("testflows", []):
        walk(tf.get("tree", {}))
    return root, suites, data


# ---------------------------------------------------------------------------
# Limit tables (.ods testtables) — stdlib ODF reader
# ---------------------------------------------------------------------------
_ODS_T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_ODS_TX = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


def _ods_cell_text(c):
    return "".join("".join(p.itertext()) for p in c.findall(_ODS_TX + "p")).strip()


def _ods_tables(path):
    """Yield each sheet as a list of rows; covered (merged) cells kept as columns."""
    root = ET.fromstring(zipfile.ZipFile(path).read("content.xml"))
    for t in root.iter(_ODS_T + "table"):
        rows = []
        for r in t.findall(".//" + _ODS_T + "table-row"):
            cells = []
            for c in list(r):
                if c.tag == _ODS_T + "table-cell":
                    val = _ods_cell_text(c)
                elif c.tag == _ODS_T + "covered-table-cell":
                    val = ""
                else:
                    continue
                rep = min(int(c.get(_ODS_T + "number-columns-repeated", "1")), 40)
                cells += [val] * rep
            rows.append(cells)
        yield rows


def _extract_ods_limits(path):
    """Return [(test, low, high)] from a limit .ods (FT sub-column when present)."""
    out = []
    for rows in _ods_tables(path):
        hi = next((i for i, r in enumerate(rows)
                   if "Test" in r and "Low Limit" in r and "High Limit" in r), None)
        if hi is None:
            continue
        hdr = rows[hi]
        t_idx, low_i, high_i = hdr.index("Test"), hdr.index("Low Limit"), hdr.index("High Limit")
        sub = rows[hi + 1] if hi + 1 < len(rows) else []
        start = hi + (2 if (len(sub) > low_i and sub[low_i] == "FT") else 1)
        for r in rows[start:]:
            if len(r) <= max(t_idx, high_i):
                continue
            test, low, high = r[t_idx].strip(), r[low_i].strip(), r[high_i].strip()
            if test and (low or high):
                out.append((test, low, high))
    return out


def _read_master_files(path):
    """If the ODS has a sheet listing child table files (a 'Files' column), return them."""
    files = []
    for rows in _ods_tables(path):
        hi = next((i for i, r in enumerate(rows) if "Files" in r), None)
        if hi is None:
            continue
        fi = rows[hi].index("Files")
        for r in rows[hi + 1:]:
            if len(r) > fi and r[fi].strip().lower().endswith(".ods"):
                files.append(r[fi].strip())
    return files


def load_limit_tables(deptree_data, root: Path):
    """Collect the .ods limit tables referenced by the prog's flows (+ master lists).

    Only flow-referenced testtables are used, so rev/insertion variants (e.g. *_cp,
    *_A10E10) that are not referenced are naturally excluded.
    """
    refs = []

    def walk(node):
        for tt in node.get("test_tables", []):
            if str(tt).lower().endswith(".ods"):
                refs.append(tt)
        for it in node.get("ordered_items", []):
            if it.get("type") == "flow":
                walk(it.get("node", {}))

    for tf in deptree_data.get("testflows", []):
        walk(tf.get("tree", {}))

    paths, seen = [], set()

    def add(p):
        p = Path(p)
        if p.exists() and str(p) not in seen:
            seen.add(str(p))
            paths.append(p)

    for tt in refs:
        add(root / "src" / tt)
    for p in list(paths):
        try:
            for sub in _read_master_files(p):
                add(root / "src" / sub)
        except Exception:  # noqa: BLE001
            pass
    return paths


def load_ods_limits(paths):
    """test_name -> set of (low, high) across all given limit tables."""
    limits = {}
    for p in paths:
        try:
            for test, low, high in _extract_ods_limits(p):
                limits.setdefault(test, set()).add((low, high))
        except Exception:  # noqa: BLE001
            continue
    return limits


def _suite_selected(ref: str, tokens) -> bool:
    last = ref.split(".")[-1].lower()
    rl = ref.lower()
    return any(t == rl or t == last or t in rl for t in tokens)


def write_csv(rows, out_path: Path):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(
        rows,
        key=lambda r: (
            str(r.get("java_file", "")).lower(),
            int(r.get("evaluate_line", "0") or 0),
            str(r.get("judge_descriptor", "")).lower(),
        ),
    )
    with out_path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def main():
    ap = argparse.ArgumentParser(description="Judge Variable Trace (JVT) — prog-scoped.")
    ap.add_argument("prog", nargs="?", help="Path to the .prog file (required unless --java)")
    ap.add_argument("--java", help="Advanced: trace a single .java directly (bypass prog)")
    ap.add_argument("--list-suites", action="store_true", help="Phase 1 only: list test suites")
    ap.add_argument("--suites", help="Comma-separated suite selection to trace")
    ap.add_argument("--all", action="store_true", help="Trace all suites in the prog")
    ap.add_argument("--out", help="Output directory")
    ap.add_argument("--project-root", help="Override project root detection")
    ap.add_argument("--stdout", action="store_true", help="Also print a summary table")
    ap.add_argument("--max-depth", type=int, default=50)
    args = ap.parse_args()

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    if args.java:
        jp = Path(args.java)
        rows = trace_java_file(jp, args.max_depth)
        out_dir = Path(args.out) if args.out else OUTPUT_ROOT / "judge-trace" / jp.stem
        out = out_dir / f"judge_trace_{ts}.csv"
        write_csv(rows, out)
        print(f"[JVT] {jp.name}: {len(rows)} judge site(s) -> {out}")
        if args.stdout:
            _print_summary(rows)
        return

    if not args.prog:
        ap.error("a .prog path is required (or use --java for advanced single-file mode)")
    prog = Path(args.prog)
    if not prog.exists():
        ap.error(f"prog not found: {prog}")

    root, suites, deptree = build_suite_map(prog, args.project_root)
    uniq_java = {}
    for ref, java, status in suites:
        if java:
            uniq_java.setdefault(str(java), []).append(ref)

    if args.list_suites or (not args.all and not args.suites):
        print(f"[JVT] {prog.stem}: {len(suites)} suite call(s), {len(uniq_java)} unique .java\n")
        seen = set()
        for ref, java, status in suites:
            if ref in seen:
                continue
            seen.add(ref)
            rel = java.relative_to(root) if java else "NOT FOUND"
            print(f"  {status:3} {ref}\n        {rel}")
        if not args.list_suites:
            print("\nPick suites with  --suites \"A,B\"  or trace everything with  --all")
        return

    tokens = [t.strip().lower() for t in args.suites.split(",")] if args.suites else None
    selected = {}
    for ref, java, status in suites:
        if not java or not java.exists():
            continue
        if args.all or (tokens and _suite_selected(ref, tokens)):
            selected.setdefault(str(java), java)

    if not selected:
        print("[JVT] no matching suites resolved to an existing .java. Try --list-suites.")
        return

    ods_limits = {}
    try:
        tables = load_limit_tables(deptree, root)
        ods_limits = load_ods_limits(tables)
        if tables:
            print(f"[JVT] limit tables: {len(tables)} loaded, {len(ods_limits)} test names")
    except Exception as exc:  # noqa: BLE001
        print(f"[JVT] WARN limit-table load failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    all_rows = []
    for java in selected.values():
        try:
            all_rows.extend(trace_java_file(java, args.max_depth, ods_limits))
        except Exception as exc:  # noqa: BLE001
            print(f"[JVT] WARN failed on {java.name}: {type(exc).__name__}: {exc}", file=sys.stderr)

    out_dir = Path(args.out) if args.out else OUTPUT_ROOT / "judge-trace" / prog.stem
    out = out_dir / f"judge_trace_{ts}.csv"
    write_csv(all_rows, out)
    filled = sum(1 for r in all_rows if r["limit_source"])
    print(f"[JVT] {prog.stem}: {len(selected)} java file(s), {len(all_rows)} judge site(s), "
          f"{filled} with limits -> {out}")
    _write_html(all_rows, out)
    if args.stdout:
        _print_summary(all_rows)


def _write_html(rows, csv_path: Path):
    """Generate the HTML report alongside the CSV, silently if gen_html_report is missing."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "gen_html_report",
            Path(__file__).parent / "gen_html_report.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        html_path = csv_path.with_suffix(".html")
        html_path.write_text(mod.generate(rows, csv_path), encoding="utf-8")
        print(f"[JVT] HTML report -> {html_path}")
    except Exception as exc:  # noqa: BLE001
        print(f"[JVT] WARN HTML generation skipped: {exc}", file=sys.stderr)


def _print_summary(rows):
    print(f"\n{'descriptor':28} {'line':>5}  {'depth':>5}  roots")
    print("-" * 78)
    for r in rows[:60]:
        print(f"{r['judge_descriptor'][:28]:28} {r['evaluate_line']:>5}  "
              f"{r['depth']:>5}  {r['root_sources'][:38]}")
    if len(rows) > 60:
        print(f"... (+{len(rows) - 60} more)")


if __name__ == "__main__":
    main()
