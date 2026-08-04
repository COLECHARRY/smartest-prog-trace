#!/usr/bin/env python3
"""
prog_dep_tree.py — SmarTest V93000 .prog dependency & execution tree analyzer.

Usage:
    python prog_dep_tree.py <path/to/program.prog> [--no-color] [--json]

Output:
    Indented tree showing every layer of dependencies reachable from the .prog file:
    .prog → testflow sections → .flow files → suites → Java TML classes
          → spec refs (Base.Specification.*) → data files (ODS/CSV)

Author: Copilot / Cole.Gao (Advantest)
"""

import re
import sys
import json
import argparse
import io
from pathlib import Path
from collections import defaultdict

# Force UTF-8 output on Windows
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# ANSI color helpers
# ---------------------------------------------------------------------------
COLORS = {
    "reset":  "\033[0m",
    "bold":   "\033[1m",
    "prog":   "\033[1;36m",   # cyan bold  – .prog
    "flow":   "\033[1;33m",   # yellow bold – .flow
    "suite":  "\033[0;32m",   # green  – suite / Java class
    "spec":   "\033[0;34m",   # blue   – spec reference
    "data":   "\033[0;35m",   # magenta – data file (ODS/CSV)
    "var":    "\033[0;37m",   # grey   – prog variable read
    "miss":   "\033[1;31m",   # red bold – MISSING file
    "ok":     "\033[0;32m",   # green  – ✓
}


def c(name: str, text: str, use_color: bool) -> str:
    if not use_color:
        return text
    return COLORS.get(name, "") + text + COLORS["reset"]


# ---------------------------------------------------------------------------
# Project root detection
# ---------------------------------------------------------------------------
def find_project_root(prog_path: Path) -> Path:
    """Walk upward from prog_path until we find a .classpath or .project file."""
    p = prog_path.parent
    for _ in range(8):
        if (p / ".classpath").exists() or (p / ".project").exists():
            return p
        p = p.parent
    # Fallback: assume prog is in src/tps/ → project root is two levels up
    return prog_path.parent.parent.parent


# ---------------------------------------------------------------------------
# .prog parser
# ---------------------------------------------------------------------------
def parse_prog(prog_path: Path) -> dict:
    raw = prog_path.read_text(encoding="utf-8", errors="replace")
    text = strip_line_comments(raw)          # ← strip comments first
    name_m = re.search(r"testprogram\s+(\w+)", text)
    prog_name = name_m.group(1) if name_m else prog_path.stem

    dutboard_m = re.search(r"dutboard\s*=\s*([\w\.]+)\s*;", text)
    dutboard = dutboard_m.group(1) if dutboard_m else None

    # testflow sections
    testflows = []
    for m in re.finditer(r"testflow\s+(\w+)\s*\{[^}]*flow\s*=\s*([\w\.]+)\s*;", text, re.DOTALL):
        testflows.append({"section": m.group(1), "flow_ref": m.group(2)})

    # program-level variables
    vars_ = {}
    for m in re.finditer(r"var\s+(?:\w+\s+)?(\w+)\s*=\s*([^;]+);", text):
        vars_[m.group(1)] = m.group(2).strip().strip('"')

    return {
        "name": prog_name,
        "file": str(prog_path),
        "dutboard": dutboard,
        "testflows": testflows,
        "vars": vars_,
    }


# ---------------------------------------------------------------------------
# .flow resolver
# ---------------------------------------------------------------------------
def resolve_flow_path(flow_ref: str, project_root: Path) -> Path | None:
    """Convert a dotted flow ref like 'testflows.DCDC' → actual .flow file path."""
    parts = flow_ref.split(".")
    # Try src/<parts[0]>/<parts[1:]>.flow
    candidate = project_root / "src" / Path(*parts[:-1]) / (parts[-1] + ".flow")
    if candidate.exists():
        return candidate
    # Some flows sit directly: src/<all parts joined by />.flow
    candidate2 = project_root / "src" / Path(*parts[0:]) / ".flow"
    # Try without the last part as filename
    candidate3 = project_root / "src" / "/".join(parts[:-1]) / (parts[-1] + ".flow")
    if candidate3.exists():
        return candidate3
    return None


def resolve_java_path(class_ref: str, project_root: Path) -> tuple[Path | None, str]:
    """Return (file_path_or_None, status_string)."""
    parts = class_ref.replace(".", "/")
    for base in ["tml", "src"]:
        candidate = project_root / base / (parts + ".java")
        if candidate.exists():
            return candidate, "✓"
    return None, "✗ MISSING"


# ---------------------------------------------------------------------------
# Spec index: scan ALL *.spec under src/ once, keyed by stem name
# ---------------------------------------------------------------------------
_spec_index: dict[str, list[Path]] = {}

def build_spec_index(project_root: Path) -> dict[str, list[Path]]:
    """Return {spec_stem: [Path, ...]} for every .spec file under src/."""
    index: dict[str, list[Path]] = {}
    for p in (project_root / "src").rglob("*.spec"):
        stem = p.stem
        index.setdefault(stem, []).append(p)
    return index


def resolve_spec(spec_ref: str, project_root: Path) -> tuple[Path | None, str]:
    """
    Resolve a setupRef like 'Base.Specification.DCDC_LDO.Spec_dcdc_ldo'.
    Strategy: the last dotted segment is the spec file stem.
    Search recursively under src/ for <stem>.spec.
    """
    global _spec_index
    if not _spec_index:
        _spec_index = build_spec_index(project_root)

    stem = spec_ref.split(".")[-1]          # e.g. "Spec_dcdc_ldo"
    matches = _spec_index.get(stem, [])
    if matches:
        rel = str(matches[0].relative_to(project_root))
        return matches[0], f"✓  {rel}"
    return None, "✗ MISSING"


# ---------------------------------------------------------------------------
# .flow parser
# ---------------------------------------------------------------------------
# setup defines aliases; execute decides which aliases actually run and in
# what order. Definitions alone are dependencies, not execution events.
SETUP_DEFINITION_RE = re.compile(
    r"\b(suite|flow)\s+([A-Za-z_]\w*)\s+calls\s+([\w\.]+)\s*[\{;]")
EXECUTE_CALL_RE = re.compile(
    r"\b([A-Za-z_]\w*)\s*\.\s*(execute)\s*\(")
SPEC_REF_RE     = re.compile(r"setupRef\(([\w\.]+)\)")
TESTTABLE_RE    = re.compile(r'testTablePath\s*=\s*"([^"]+)"')
NODE_CONF_RE    = re.compile(r'nodeConfigurePath\s*=\s*"([^"]+)"')
DATA_PATH_RE    = re.compile(r'"(/src/[^"]+\.(?:ods|csv))"')
PROGVAR_RE      = re.compile(r'testProgramVariables\.get\w+\("(\w+)"\)')


def strip_line_comments(text: str) -> str:
    """Remove // line comments from SmarTest flow/prog source text.
    Keeps the newline so line numbers stay aligned.
    Handles strings naively (sufficient for flow files where strings
    don't contain //).
    """
    result = []
    for line in text.splitlines():
        idx = line.find("//")
        if idx >= 0:
            line = line[:idx]
        result.append(line)
    return "\n".join(result)


def _find_matching_brace(text: str, open_idx: int) -> int:
    """Return the matching `}` while ignoring strings and block comments."""
    depth, i, state = 0, open_idx, "code"
    while i < len(text):
        char = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if state == "code":
            if char == '"':
                state = "string"
            elif char == "'":
                state = "char"
            elif char == "/" and nxt == "*":
                state = "block_comment"
                i += 1
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return i
        elif state in {"string", "char"}:
            if char == "\\":
                i += 1
            elif (state == "string" and char == '"') or (state == "char" and char == "'"):
                state = "code"
        elif state == "block_comment" and char == "*" and nxt == "/":
            state = "code"
            i += 1
        i += 1
    return len(text)


def _extract_named_block(text: str, name: str) -> tuple[str, int]:
    """Return (`body`, absolute body start) for a named braced block."""
    match = re.search(r"\b" + re.escape(name) + r"\s*\{", text)
    if not match:
        return "", -1
    open_idx = text.find("{", match.start())
    close_idx = _find_matching_brace(text, open_idx)
    return text[open_idx + 1:close_idx], open_idx + 1


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def parse_flow(flow_path: Path) -> dict:
    raw = flow_path.read_text(encoding="utf-8", errors="replace")
    text = strip_line_comments(raw)          # ← strip comments first
    setup_body, setup_start = _extract_named_block(text, "setup")
    execute_body, execute_start = _extract_named_block(text, "execute")

    setup_definitions = []
    definitions_by_alias = {}
    for match in SETUP_DEFINITION_RE.finditer(setup_body):
        definition = {
            "type": match.group(1),
            "alias": match.group(2),
            "ref": match.group(3),
            "line": _line_of(text, setup_start + match.start()),
        }
        setup_definitions.append(definition)
        definitions_by_alias[definition["alias"]] = definition

    execution = []
    unresolved_execution = []
    for match in EXECUTE_CALL_RE.finditer(execute_body):
        alias, method = match.groups()
        line = _line_of(text, execute_start + match.start())
        definition = definitions_by_alias.get(alias)
        if definition is None:
            unresolved_execution.append({
                "alias": alias, "method": method, "line": line,
            })
            continue
        execution.append({
            "type": definition["type"],
            "alias": alias,
            "ref": definition["ref"],
            "method": method,
            "line": line,
            "setup_line": definition["line"],
        })

    executed_aliases = {item["alias"] for item in execution}
    setup_only = [
        definition for definition in setup_definitions
        if definition["alias"] not in executed_aliases
    ]
    # Preserve the old `calls` interface, but it now correctly means executed
    # calls only. Duplicates remain meaningful and are retained.
    calls = [(item["type"], item["ref"]) for item in execution]
    # Use dict.fromkeys to deduplicate while preserving first-seen order
    return {
        "calls":        calls,
        "setup_definitions": setup_definitions,
        "execution":    execution,
        "setup_only":   setup_only,
        "unresolved_execution": unresolved_execution,
        "spec_refs":    list(dict.fromkeys(SPEC_REF_RE.findall(text))),
        "test_tables":  list(dict.fromkeys(TESTTABLE_RE.findall(text))),
        "node_configs": list(dict.fromkeys(NODE_CONF_RE.findall(text))),
        "data_paths":   list(dict.fromkeys(DATA_PATH_RE.findall(text))),
        "prog_vars":    list(dict.fromkeys(PROGVAR_RE.findall(text))),
    }


# ---------------------------------------------------------------------------
# Recursive flow tree builder
# ---------------------------------------------------------------------------
def build_flow_node(flow_ref: str, project_root: Path, call_stack: set) -> dict:
    """Build a tree node for a flow reference.
    call_stack tracks the current recursion path to detect cycles.
    Unlike a 'visited' set, the same flow CAN appear in multiple branches —
    only direct ancestors trigger a CYCLE marker.
    """
    if flow_ref in call_stack:
        return {"flow_ref": flow_ref, "file": None, "status": "⚠ CYCLE",
                "parsed": None, "ordered_items": []}

    node = {"flow_ref": flow_ref, "file": None, "status": "✗ MISSING",
            "parsed": None, "ordered_items": []}

    flow_path = resolve_flow_path(flow_ref, project_root)
    if flow_path:
        node["file"] = str(flow_path.relative_to(project_root))
        node["status"] = "✓"
        node["parsed"] = parse_flow(flow_path)

        call_stack.add(flow_ref)
        for call in node["parsed"]["execution"]:
            call_type, ref = call["type"], call["ref"]
            if call_type == "suite":
                java_path, java_status = resolve_java_path(ref, project_root)
                node["ordered_items"].append({
                    "type": "suite",
                    "alias": call["alias"],
                    "ref": ref,
                    "execute_line": call["line"],
                    "setup_line": call["setup_line"],
                    "java_path": str(java_path.relative_to(project_root)) if java_path else None,
                    "java_status": java_status,
                })
            elif call_type == "flow":
                sub_node = build_flow_node(ref, project_root, call_stack)
                node["ordered_items"].append({
                    "type": "flow", "alias": call["alias"], "ref": ref,
                    "execute_line": call["line"], "setup_line": call["setup_line"],
                    "node": sub_node,
                })
        call_stack.discard(flow_ref)

    return node


# ---------------------------------------------------------------------------
# Tree printer
# ---------------------------------------------------------------------------
def print_tree(prog_info: dict, project_root: Path, use_color: bool, out=None):
    if out is None:
        out = sys.stdout

    def pr(text, indent=0, color=None):
        prefix = "    " * indent
        line = prefix + (c(color, text, use_color) if color else text)
        print(line, file=out)

    pr(f"[.prog] {prog_info['name']}", color="prog")
    pr(f"  file : {prog_info['file']}", color="prog")
    if prog_info["dutboard"]:
        cfg_parts = prog_info["dutboard"].split(".")
        cfg_file = project_root / "src" / Path(*cfg_parts[:-1]) / (cfg_parts[-1] + ".dbd")
        cfg_status = "✓" if cfg_file.exists() else "✗ MISSING"
        pr(f"  dutboard : {prog_info['dutboard']}  [{cfg_status}]")

    if prog_info["vars"]:
        pr("  vars :")
        for k, v in prog_info["vars"].items():
            pr(f"    {k} = {v}", color="var")

    visited_flows: set = set()

    for tf in prog_info["testflows"]:
        pr(f"\n  ┌─ testflow [{tf['section']}]  →  {tf['flow_ref']}", color="flow")
        flow_node = build_flow_node(tf["flow_ref"], project_root, visited_flows)
        print_flow_node(flow_node, project_root, use_color, depth=2, out=out)


def print_flow_node(node: dict, project_root: Path, use_color: bool, depth: int, out=None):
    if out is None:
        out = sys.stdout

    indent = "    " * depth
    stat_color = "ok" if node["status"] == "✓" else "miss"

    file_str = f"  [{node['file']}]" if node["file"] else "  [NOT FOUND]"
    print(indent + c(stat_color, f"{node['status']} {node['flow_ref']}{file_str}", use_color), file=out)

    p = node.get("parsed")
    if not p:
        return

    # Spec refs (unique, flow-level declarations)
    for spec in p["spec_refs"]:
        _, spec_status = resolve_spec(spec, project_root)
        color = "spec" if spec_status.startswith("✓") else "miss"
        print(indent + "  " + c(color, f"spec  {spec}  [{spec_status}]", use_color), file=out)

    # Test table / data files
    for tt in p["test_tables"]:
        tf_path = project_root / "src" / tt
        ok = "✓" if tf_path.exists() else "✗ MISSING"
        print(indent + "  " + c("data", f"data  {tt}  [{ok}]", use_color), file=out)

    for dp in p["data_paths"]:
        dp_path = project_root / dp.lstrip("/")
        ok = "✓" if dp_path.exists() else "✗ MISSING"
        print(indent + "  " + c("data", f"data  {dp}  [{ok}]", use_color), file=out)

    for nc in p["node_configs"]:
        nc_path = project_root / nc.lstrip("/")
        ok = "✓" if nc_path.exists() else "✗ MISSING"
        print(indent + "  " + c("data", f"csv   {nc}  [{ok}]", use_color), file=out)

    # Prog variable reads
    for pv in p["prog_vars"]:
        print(indent + "  " + c("var", f"var   testProgramVariables.get('{pv}')", use_color), file=out)

    # Definitions remain useful metadata, but setup-only entries are explicitly
    # separated from the execution tree and are never recursively expanded.
    for definition in p.get("setup_only", []):
        print(indent + "  " + c(
            "var",
            f"setup-only {definition['type']} {definition['alias']} → "
            f"{definition['ref']}  [setup L{definition['line']}; not executed]",
            use_color,
        ), file=out)

    for unresolved in p.get("unresolved_execution", []):
        print(indent + "  " + c(
            "miss",
            f"unresolved execute {unresolved['alias']}.{unresolved['method']}() "
            f"[L{unresolved['line']}]",
            use_color,
        ), file=out)

    # Suites and sub-flows in execution order (duplicates preserved)
    for item in node.get("ordered_items", []):
        if item["type"] == "suite":
            color = "suite" if item["java_status"] == "✓" else "miss"
            rel = item["java_path"] if item["java_path"] else "NOT FOUND"
            print(indent + "  " + c(
                color,
                f"suite {item['alias']} → {item['ref']}  "
                f"[execute L{item['execute_line']}; {item['java_status']}  {rel}]",
                use_color,
            ), file=out)
        elif item["type"] == "flow":
            print(indent + f"  ├─ sub-flow {item['alias']} "
                  f"[execute L{item['execute_line']}]:", file=out)
            print_flow_node(item["node"], project_root, use_color, depth + 1, out=out)


# ---------------------------------------------------------------------------
# JSON output
# ---------------------------------------------------------------------------
def build_json_tree(prog_info: dict, project_root: Path) -> dict:
    call_stack: set = set()
    result = {
        "prog": prog_info["name"],
        "file": prog_info["file"],
        "dutboard": prog_info["dutboard"],
        "vars": prog_info["vars"],
        "testflows": [],
    }
    for tf in prog_info["testflows"]:
        flow_node = build_flow_node(tf["flow_ref"], project_root, call_stack)
        result["testflows"].append({
            "section": tf["section"],
            "flow_ref": tf["flow_ref"],
            "tree": flow_node,
        })
    return result


def node_to_json(node: dict, project_root: Path) -> dict:
    p = node.get("parsed") or {}
    spec_resolved = []
    for spec in p.get("spec_refs", []):
        spec_path, spec_status = resolve_spec(spec, project_root)
        spec_resolved.append({
            "ref": spec,
            "file": str(spec_path.relative_to(project_root)) if spec_path else None,
            "status": spec_status,
        })
    ordered_items = []
    for item in node.get("ordered_items", []):
        if item["type"] == "suite":
            ordered_items.append({
                "type": "suite",
                "alias": item["alias"],
                "ref": item["ref"],
                "execute_line": item["execute_line"],
                "setup_line": item["setup_line"],
                "file": item["java_path"],
                "status": item["java_status"],
            })
        elif item["type"] == "flow":
            ordered_items.append({
                "type": "flow",
                "alias": item["alias"],
                "ref": item["ref"],
                "execute_line": item["execute_line"],
                "setup_line": item["setup_line"],
                "node": node_to_json(item["node"], project_root),
            })
    return {
        "flow_ref": node["flow_ref"],
        "file": node["file"],
        "status": node["status"],
        "setup_definitions": p.get("setup_definitions", []),
        "execution": p.get("execution", []),
        "setup_only": p.get("setup_only", []),
        "unresolved_execution": p.get("unresolved_execution", []),
        "spec_refs": spec_resolved,
        "test_tables": p.get("test_tables", []),
        "data_paths": p.get("data_paths", []),
        "node_configs": p.get("node_configs", []),
        "prog_vars": p.get("prog_vars", []),
        "ordered_items": ordered_items,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="Analyze SmarTest V93000 .prog dependency & execution tree."
    )
    parser.add_argument("prog", help="Path to the .prog file")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI color output")
    parser.add_argument("--json", action="store_true", help="Output as JSON instead of tree")
    parser.add_argument("--project-root", help="Override project root detection")
    parser.add_argument(
        "--output",
        help="Output file path (default: outputFiles/<prog_name>_dep_tree.txt or .json)",
        default=None,
    )
    args = parser.parse_args()

    prog_path = Path(args.prog).resolve()
    if not prog_path.exists():
        print(f"ERROR: .prog file not found: {prog_path}", file=sys.stderr)
        sys.exit(1)

    project_root = Path(args.project_root).resolve() if args.project_root else find_project_root(prog_path)

    prog_info = parse_prog(prog_path)

    # Resolve output path
    ext = ".json" if args.json else ".txt"
    if args.output:
        out_path = Path(args.output)
    else:
        # Default: outputFiles/prog-dep-tree/ at agent root (two levels up from tools/prog-dep-tree/)
        tool_dir = Path(__file__).parent
        out_dir = tool_dir.parent.parent / "outputFiles" / tool_dir.name
        out_path = out_dir / f"{prog_info['name']}_dep_tree{ext}"

    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Build content
    if args.json:
        call_stack: set = set()
        data = {
            "prog": prog_info["name"],
            "file": str(prog_path),
            "project_root": str(project_root),
            "dutboard": prog_info["dutboard"],
            "vars": prog_info["vars"],
            "testflows": [
                {
                    "section": tf["section"],
                    "flow_ref": tf["flow_ref"],
                    "tree": node_to_json(build_flow_node(tf["flow_ref"], project_root, call_stack), project_root),
                }
                for tf in prog_info["testflows"]
            ],
        }
        content = json.dumps(data, indent=2, ensure_ascii=False)
        out_path.write_text(content, encoding="utf-8")
        print(content)
    else:
        # Write plain-text tree to file (no color), print colored version to terminal
        with out_path.open("w", encoding="utf-8") as f:
            print_tree(prog_info, project_root, use_color=False, out=f)
        use_color = not args.no_color and sys.stdout.isatty()
        print_tree(prog_info, project_root, use_color=use_color)

    print(f"\n✓ Report saved → {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
