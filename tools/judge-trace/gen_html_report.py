#!/usr/bin/env python3
"""gen_html_report.py — Render judge_trace CSV as a self-contained HTML report.

Usage:
    python tools/judge-trace/gen_html_report.py <judge_trace_*.csv> [--out report.html]
    python tools/judge-trace/gen_html_report.py <judge_trace_*.csv>  # writes alongside CSV

The HTML is fully self-contained (no CDN); open in any browser.
"""
import argparse
import csv
import html as _html
import json
import re
import sys
from datetime import datetime
from pathlib import Path

IGNORED_UNKNOWN_NAMES = {
  "context", "measurement", "double", "long", "integer", "float", "short",
  "byte", "boolean", "character", "string", "math", "system", "arrays",
  "collections", "objects", "optional", "list", "map", "set", "arraylist",
  "hashmap", "linkedlist", "hashset", "vector", "object", "number", "thread",
  "exception", "comparator", "stream", "files", "paths", "pattern", "matcher",
  "class", "stringbuilder", "stringbuffer", "iterable", "iterator", "collection",
  "deque", "queue", "linkedhashmap", "linkedhashset", "treemap", "treeset",
  "concurrenthashmap", "enummap", "enumset", "bigdecimal", "biginteger",
  "collectors", "supplier", "consumer", "function", "predicate", "atomicinteger",
  "atomiclong", "localdate", "localdatetime", "instant", "duration", "uuid",
}

CATEGORY_PRIORITY = {
  "MEAS": 0, "TPVAR": 1, "HW": 2, "IN": 3, "FIELD": 4,
  "CALL": 5, "CONST": 6, "UNKNOWN": 7, "UNCLASSIFIED": 8,
}


def H(s: str) -> str:
    return _html.escape(str(s))


def _ignored_unknown_name(name: str) -> bool:
  lowered = name.lower()
  return lowered in IGNORED_UNKNOWN_NAMES or lowered.startswith("measurement")


def _clean_roots(roots) -> list[str]:
  if isinstance(roots, str):
    items = [item.strip() for item in roots.split(",")]
  elif isinstance(roots, list):
    items = [str(item).strip() for item in roots]
  else:
    items = []
  cleaned = []
  for item in items:
    if not item:
      continue
    if item.startswith("UNKNOWN:"):
      name = item.split(":", 1)[1]
      if _ignored_unknown_name(name):
        continue
    if item not in cleaned:
      cleaned.append(item)
  return cleaned


def roots_text(roots) -> str:
  cleaned = _clean_roots(roots)
  return H(", ".join(cleaned) if cleaned else "—")


def limit_badge(low: str, high: str, source: str) -> str:
  if not source:
    return '<span class="limit-text">no limit</span>'
  if source.startswith("ods-ambiguous"):
    label = "ODS-ambiguous"
  elif source == "ods":
    label = "ODS"
  elif source == "java":
    label = "Java"
  else:
    label = source
  lo = H(low) if low else "?"
  hi = H(high) if high else "?"
  return f'<span class="limit-text">[{lo}, {hi}] · {H(label)}</span>'


def _definition_name(node: dict) -> str:
  if node.get("kind") != "ASSIGN":
    return ""
  text = str(node.get("text", "")).strip()
  mutation = re.match(r"([A-Za-z_]\w*)\s*\.\s*set\s*\(", text)
  if mutation:
    return mutation.group(1)
  assignment = re.match(
    r"(?:[A-Za-z_$][\w$<>,.?\[\]]*\s+)?([A-Za-z_]\w*)\s*=", text)
  if assignment:
    return assignment.group(1)
  declaration = re.match(
    r"[A-Za-z_$][\w$<>,.?\[\]]*\s+([A-Za-z_]\w*)$", text)
  return declaration.group(1) if declaration else ""


def _set_category(categories: dict, name: str, category: str):
  if not name or _ignored_unknown_name(name):
    return
  current = categories.get(name, "UNCLASSIFIED")
  if CATEGORY_PRIORITY.get(category, 99) < CATEGORY_PRIORITY.get(current, 99):
    categories[name] = category


def _variable_catalog(nodes: list, helpers: list) -> tuple[set, dict]:
  all_nodes = list(nodes)
  for helper in helpers:
    all_nodes.extend(helper.get("nodes", []))
  names, categories = set(), {}
  definitions = {}
  for node in all_nodes:
    definition = _definition_name(node)
    if definition:
      names.add(definition)
      definitions[(definition, node.get("line"))] = node
    for use in node.get("uses", []):
      if isinstance(use, dict) and use.get("name"):
        names.add(str(use["name"]))
    generic_categories = []
    for root in _clean_roots(node.get("roots", [])):
      category, sep, name = root.partition(":")
      if sep:
        names.add(name)
        _set_category(categories, name, category)
      else:
        generic_categories.append(category)
    if definition:
      for category in generic_categories:
        _set_category(categories, definition, category)
  for node in all_nodes:
    for use in node.get("uses", []):
      if not isinstance(use, dict):
        continue
      name, line = str(use.get("name", "")), use.get("line")
      source = definitions.get((name, line))
      if source:
        for root in _clean_roots(source.get("roots", [])):
          _set_category(categories, name, root.split(":", 1)[0])
  names = {name for name in names if not _ignored_unknown_name(name)}
  return names, categories


def _render_variable_code(text: str, names: set, categories: dict,
              definition: str = "") -> str:
  """Escape Java text and wrap only known variables as plain clickable tokens."""
  rendered, i, length = [], 0, len(text)
  while i < length:
    char = text[i]
    if char in {'"', "'"}:
      quote, start = char, i
      i += 1
      while i < length:
        if text[i] == "\\":
          i += 2
          continue
        if text[i] == quote:
          i += 1
          break
        i += 1
      rendered.append(H(text[start:i]))
      continue
    if char.isalpha() or char == "_":
      start = i
      i += 1
      while i < length and (text[i].isalnum() or text[i] == "_"):
        i += 1
      ident = text[start:i]
      if ident in names:
        category = categories.get(ident, "UNCLASSIFIED")
        role = " definition" if ident == definition else ""
        rendered.append(
          f'<button type="button" class="var-token{role}" '
          f'data-var="{H(ident)}" data-category="{H(category)}" '
          f'onclick="selectVariable(event,this)">{H(ident)}</button>')
      else:
        rendered.append(H(ident))
      continue
    rendered.append(H(char))
    i += 1
  return "".join(rendered)


def render_chain(chain_text: str) -> str:
    lines = chain_text.replace("\r\n", "\n").split("\n")
    parts = []
    for line in lines:
        if not line.strip():
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        depth = indent // 2

        # Keep dependency view monochrome; source categories are available by
        # selecting variables in the Java Source Flow view.
        if "-> ROOT MEAS" in line or line.strip().startswith("[MEAS]"):
          cls, dot = "cl-root", "◆"
        elif "-> ROOT TPVAR" in line:
          cls, dot = "cl-root", "◆"
        elif "-> ROOT HW" in line or line.strip().startswith("[HW]"):
          cls, dot = "cl-root", "◆"
        elif "-> ROOT FIELD" in line:
          cls, dot = "cl-root", "◆"
        elif "-> ROOT IN" in line:
          cls, dot = "cl-root", "◆"
        elif "-> ROOT CONST" in line:
          cls, dot = "cl-root", "◆"
        elif "-> ROOT UNKNOWN" in line:
          cls, dot = "cl-root", "◆"
        elif "-> ROOT CALL" in line or "CALL_" in line:
          cls, dot = "cl-root", "◆"
        elif "-> into " in line:
            cls, dot = "cl-helper", "↳"
        elif "[cycle]" in line:
            cls, dot = "cl-cycle", "🔄"
        elif "max-depth" in line:
            cls, dot = "cl-maxdepth", "…"
        elif "UnisocEfuse.setWriteValue" in line:
          cls, dot = "cl-root-entry", "→"
        else:
            cls, dot = "cl-normal", "·"

        pad = depth * 18
        parts.append(
            f'<div class="cl {cls}" style="padding-left:{pad}px">'
            f'<span class="dot">{dot}</span>{H(stripped)}</div>'
        )
    return "\n".join(parts)


def _valid_source_line(value): return type(value) is int and value > 0


CONTROL_KINDS = {"FOR", "IF", "ELSE_IF", "ELSE"}
SOURCE_NODE_KINDS = CONTROL_KINDS | {"ASSIGN", "WRITE", "RETURN"}


def _valid_source_nodes(items):
  if not isinstance(items, list):
    return False
  ids = set()
  previous_line = 0
  for node in items:
    if not isinstance(node, dict):
      return False
    node_id = node.get("id")
    if not isinstance(node_id, str) or not node_id or node_id in ids:
      return False
    ids.add(node_id)
    if node.get("kind") not in SOURCE_NODE_KINDS:
      return False
    line = node.get("line")
    if not _valid_source_line(line) or line < previous_line:
      return False
    previous_line = line
    if not isinstance(node.get("text"), str):
      return False
    if not isinstance(node.get("parent_id"), str):
      return False
    uses = node.get("uses")
    if (not isinstance(uses, list)
        or not all(isinstance(use, dict)
               and isinstance(use.get("name"), str)
               and bool(use.get("name"))
               and _valid_source_line(use.get("line"))
               for use in uses)):
      return False
    roots = node.get("roots")
    if not isinstance(roots, list) or not all(isinstance(root, str) for root in roots):
      return False

  node_by_id = {node["id"]: node for node in items}
  for node in items:
    parent_id = node["parent_id"]
    if parent_id:
      parent = node_by_id.get(parent_id)
      if parent is None or parent["kind"] not in CONTROL_KINDS:
        return False
    seen = {node["id"]}
    while parent_id:
      if parent_id in seen:
        return False
      seen.add(parent_id)
      parent = node_by_id.get(parent_id)
      if parent is None:
        return False
      if parent["line"] > node["line"]:
        return False
      parent_id = parent["parent_id"]
  return True


def render_source_flow(source_flow_json: str) -> str:
    try:
        flow = json.loads(source_flow_json)
        if not isinstance(flow, dict):
            return ""
        if flow.get("version") != 1:
          return ""
        nodes = flow.get("nodes", [])
        helpers = flow.get("helpers", [])
        if not nodes or not _valid_source_nodes(nodes) or not isinstance(helpers, list):
            return ""
        for helper in helpers:
            if (not isinstance(helper, dict)
              or not isinstance(helper.get("name"), str)
              or not helper.get("name")
                    or not _valid_source_line(helper.get("call_line", 0))
                    or not _valid_source_nodes(helper.get("nodes", []))):
                return ""
    except (TypeError, ValueError, OverflowError):
        return ""

    variable_names, categories = _variable_catalog(nodes, helpers)

    def render_nodes(items):
        node_by_id = {str(node.get("id", "")): node for node in items}

        def node_depth(node):
            depth, seen = 0, set()
            parent_id = str(node.get("parent_id", ""))
            while parent_id and parent_id in node_by_id and parent_id not in seen:
                seen.add(parent_id)
                depth += 1
                parent_id = str(node_by_id[parent_id].get("parent_id", ""))
            return depth

        rendered = []
        for node in items:
            kind = str(node.get("kind", ""))
            line = int(node.get("line", 0) or 0)
            depth = node_depth(node)
            definition = _definition_name(node)
            code = _render_variable_code(
                str(node.get("text", "")), variable_names, categories, definition)
            rendered.append(
                f'<div class="flow-node" data-kind="{H(kind)}" '
                f'style="--flow-depth:{depth}">'
                f'<span class="line-no">L{line:03d}</span>'
                f'<span class="flow-branch"></span>'
                f'<div class="flow-content"><code>{code}</code></div></div>'
            )
        return "".join(rendered)

    sections = [
        '<div class="variable-inspector" aria-live="polite">'
        '选择变量以高亮其定义和引用</div>',
        f'<div class="source-flow-nodes">{render_nodes(nodes)}</div>',
    ]
    for helper in helpers:
        helper_nodes = helper.get("nodes", [])
        if not helper_nodes:
            continue
        call_line = int(helper.get("call_line", 0) or 0)
        sections.append(
            '<details class="helper-flow"><summary>'
            f'Helper {H(helper.get("name", "?"))}() · called at L{call_line:03d}'
            f'</summary>{render_nodes(helper_nodes)}</details>')
    return "".join(sections)


def generate(rows: list, csv_path: Path) -> str:
    # Group by java_file (preserving sorted order which is by file+line)
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["java_file"], []).append(row)

    total = len(rows)
    with_lim = sum(1 for r in rows if r.get("limit_source"))
    unique_tml = len(groups)
    gen_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    csv_name = H(csv_path.name)

    # Build TML sections
    sections_html = []
    for java_file, file_rows in groups.items():
        tml = Path(java_file).stem
        cls_name = file_rows[0].get("class", "")
        lim_cnt = sum(1 for r in file_rows if r.get("limit_source"))

        entries_html = []
        for i, row in enumerate(file_rows):
            desc = row.get("judge_descriptor", "")
            ev_line = row.get("evaluate_line", "")
            method = row.get("method", "")
            depth = row.get("depth", "")
            expr = row.get("judged_value_expr", "")
            chain = row.get("trace_chain", "")
            roots = ", ".join(_clean_roots(row.get("root_sources", "")))
            low = row.get("low_limit", "")
            high = row.get("high_limit", "")
            source = row.get("limit_source", "")
            source_flow = render_source_flow(row.get("source_flow_json", ""))

            entry_id = f"{H(tml)}-{i}"
            if source_flow:
                trace_views = f"""
                  <div class="view-tabs" role="tablist">
                    <button class="view-tab active" onclick="switchView(event,this,'flow')">Java Source Flow</button>
                    <button class="view-tab" onclick="switchView(event,this,'deps')">Calculation Dependencies</button>
                  </div>
                  <div class="flow-panel active">{source_flow}</div>
                  <div class="deps-panel"><div class="chain-box">{render_chain(chain)}</div></div>"""
                root_summary = ""
            else:
                trace_views = f'<div class="chain-box">{render_chain(chain)}</div>'
                root_summary = f"""
                  <div class="roots-row">
                    <span class="lbl">root sources:</span>
                    <span class="root-text">{roots_text(roots)}</span>
                  </div>"""
            entries_html.append(f"""
              <div class="entry" id="{entry_id}" data-roots="{H(roots)}" data-desc="{H(desc)}">
                <div class="entry-hdr" onclick="toggleEntry(this)">
                  <span class="chevron">▶</span>
                  <span class="e-desc">{H(desc)}</span>
                  <span class="e-meta">L{H(ev_line)} · <em>{H(method)}()</em> · depth {H(depth)}</span>
                  <span class="e-lim">{limit_badge(low, high, source)}</span>
                </div>
                <div class="entry-body">
                  <div class="expr-row">
                    <span class="lbl">write value:</span>
                    <code>{H(expr)}</code>
                  </div>
                  {root_summary}
                  {trace_views}
                </div>
              </div>""")

        sections_html.append(f"""
        <div class="tml-group" data-tml="{H(tml)}">
          <div class="tml-hdr" onclick="toggleGroup(this)">
            <span class="chevron">▼</span>
            <span class="tml-name">{H(tml)}</span>
            <span class="tml-class">class <em>{H(cls_name)}</em></span>
            <span class="tml-cnt">{len(file_rows)} efuse write(s)</span>
            <span class="tml-lim-cnt">{lim_cnt} with limits</span>
            <span class="tml-path" title="{H(java_file)}">{H(java_file)}</span>
          </div>
          <div class="tml-body">{''.join(entries_html)}</div>
        </div>""")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>JVT Report — {csv_name}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
  font-size:13px;background:#f1f5f9;color:#1e293b}}
a{{color:#3b82f6}}

/* ── top bar ── */
.topbar{{background:#0f172a;color:#e2e8f0;padding:12px 24px;
  display:flex;align-items:center;gap:16px;position:sticky;top:0;z-index:100;
  box-shadow:0 2px 8px #0005}}
.topbar h1{{font-size:15px;font-weight:700;color:#f8fafc;white-space:nowrap}}
.topbar .subtitle{{font-size:11px;color:#94a3b8}}
.stats{{display:flex;gap:12px;margin-left:auto}}
.stat{{text-align:center}}
.stat .n{{font-size:18px;font-weight:700;color:#38bdf8}}
.stat .l{{font-size:10px;color:#94a3b8}}

/* ── toolbar ── */
.toolbar{{background:#fff;border-bottom:1px solid #e2e8f0;padding:8px 24px;
  display:flex;gap:10px;align-items:center;position:sticky;top:52px;z-index:99}}
.toolbar input{{flex:1;max-width:320px;padding:5px 10px;border:1px solid #cbd5e1;
  border-radius:6px;font-size:12px;outline:none}}
.toolbar input:focus{{border-color:#3b82f6;box-shadow:0 0 0 2px #3b82f620}}
.filter-control{{font-size:11px;color:#475569;display:flex;align-items:center;gap:5px}}
.filter-control select{{border:1px solid #cbd5e1;background:#fff;color:#334155;
  padding:4px 7px;border-radius:3px;font-size:11px}}
.btn{{padding:4px 12px;border-radius:6px;font-size:12px;cursor:pointer;
  border:1px solid #cbd5e1;background:#f8fafc;color:#374151}}
.btn:hover{{background:#e2e8f0}}

/* ── main ── */
.main{{max-width:1400px;margin:16px auto;padding:0 16px;display:flex;flex-direction:column;gap:12px}}

/* ── TML group ── */
.tml-group{{background:#fff;border-radius:10px;box-shadow:0 1px 4px #0001;
  overflow:hidden;border:1px solid #e2e8f0}}
.tml-hdr{{display:flex;align-items:center;gap:10px;padding:11px 16px;
  cursor:pointer;user-select:none;background:#f8fafc;
  border-bottom:1px solid #e2e8f0;transition:background .1s}}
.tml-hdr:hover{{background:#f1f5f9}}
.tml-hdr .chevron{{font-size:10px;color:#64748b;transition:transform .2s;min-width:12px}}
.tml-hdr.collapsed .chevron{{transform:rotate(-90deg)}}
.tml-name{{font-weight:700;font-size:14px;color:#0f172a}}
.tml-class{{color:#64748b;font-size:12px}}
.tml-cnt{{margin-left:auto;color:#475569;font-size:11px;font-weight:600}}
.tml-lim-cnt{{color:#64748b;font-size:11px}}
.tml-path{{color:#94a3b8;font-size:10px;max-width:400px;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;direction:rtl;text-align:left}}
.tml-body{{padding:8px;display:flex;flex-direction:column;gap:6px}}
.tml-body.collapsed{{display:none}}

/* ── entry ── */
.entry{{border:1px solid #e2e8f0;border-radius:8px;overflow:hidden}}
.entry.hidden{{display:none}}
.entry-hdr{{display:flex;align-items:center;gap:8px;padding:8px 12px;
  cursor:pointer;user-select:none;background:#fafafa;transition:background .1s}}
.entry-hdr:hover{{background:#f1f5f9}}
.entry-hdr .chevron{{font-size:10px;color:#94a3b8;transition:transform .2s;min-width:12px}}
.entry-hdr.open .chevron{{transform:rotate(90deg)}}
.e-desc{{font-weight:700;color:#1e293b;font-size:13px;font-family:monospace}}
.e-meta{{color:#64748b;font-size:11px}}
.e-lim{{margin-left:auto}}
.limit-text{{color:#64748b;font-size:11px;font-weight:500}}
.entry-body{{padding:10px 14px;background:#fff;border-top:1px solid #f1f5f9;display:none}}
.entry-body.open{{display:block}}

/* ── expr / roots ── */
.expr-row,.roots-row{{display:flex;align-items:flex-start;gap:8px;
  padding:4px 0;border-bottom:1px solid #f1f5f9;margin-bottom:6px}}
.lbl{{font-size:11px;font-weight:600;color:#64748b;min-width:90px;padding-top:1px}}
.expr-row code{{font-family:monospace;background:#f8fafc;border:1px solid #e2e8f0;
  border-radius:4px;padding:2px 6px;font-size:12px;word-break:break-all}}

/* ── source flow ── */
.view-tabs{{display:flex;gap:4px;margin:10px 0 6px;border-bottom:1px solid #cbd5e1}}
.view-tab{{border:0;background:transparent;color:#64748b;padding:6px 10px;
  font-size:11px;font-weight:700;cursor:pointer;border-bottom:2px solid transparent}}
.view-tab.active{{color:#1d4ed8;border-bottom-color:#1d4ed8}}
.flow-panel,.deps-panel{{display:none}}
.flow-panel.active,.deps-panel.active{{display:block}}
.source-flow-nodes{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;
  background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:7px 0}}
.flow-node{{display:grid;grid-template-columns:54px calc(var(--flow-depth) * 22px + 12px) 1fr;
  min-height:30px;align-items:start}}
.line-no{{color:#94a3b8;text-align:right;padding:6px 8px 0 0;font-variant-numeric:tabular-nums;
  font-size:11px;user-select:none}}
.flow-branch{{height:100%;position:relative;border-left:1px solid #cbd5e1;
  margin-left:calc(var(--flow-depth) * 22px + 5px)}}
.flow-branch::after{{content:"";position:absolute;top:14px;left:0;width:8px;
  border-top:1px solid #cbd5e1}}
.flow-content{{padding:4px 10px 5px 0;min-width:0}}
.flow-content code{{white-space:pre-wrap;word-break:break-word;color:#1e293b;font-size:12px}}
.variable-inspector{{margin:8px 0 6px;padding:6px 9px;border-left:3px solid #94a3b8;
  color:#475569;background:#f8fafc;font-size:11px}}
.var-token{{font:inherit;color:inherit;background:transparent;border:0;border-bottom:1px dotted #94a3b8;
  border-radius:0;padding:0;margin:0;cursor:pointer}}
.var-token:hover{{background:#fef3c7}}
.var-token.definition{{font-weight:700}}
.var-token.var-selected{{background:#fde68a;border-bottom-color:#92400e;outline:1px solid #f59e0b}}
.flow-node.var-linked-node .flow-content{{background:#fffbeb}}
.helper-flow{{margin-top:8px;border:1px solid #ddd6fe;border-radius:6px;background:#faf5ff}}
.helper-flow summary{{cursor:pointer;padding:7px 10px;color:#6d28d9;font-weight:700}}
.helper-flow .source-flow-nodes{{border-width:1px 0 0;border-radius:0 0 6px 6px}}

/* ── chain ── */
.chain-box{{font-family:monospace;font-size:12px;line-height:1.7;
  background:#0f172a;border-radius:6px;padding:10px 14px;
  overflow-x:auto;margin-top:6px;color:#e2e8f0}}
.cl{{white-space:pre;display:flex;align-items:baseline;gap:5px}}
.dot{{font-size:10px;min-width:14px;text-align:center}}
.cl-root-entry{{color:#f8fafc;font-weight:700}}
.cl-root{{color:#cbd5e1}}
.cl-helper{{color:#cbd5e1;font-style:italic}}
.cl-cycle{{color:#cbd5e1;font-style:italic}}
.cl-maxdepth{{color:#6b7280;font-style:italic}}
.cl-normal{{color:#cbd5e1}}

.root-text{{color:#64748b;font:11px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace}}

/* ── empty ── */
.empty{{text-align:center;padding:48px;color:#94a3b8;font-size:14px}}
</style>
</head>
<body>

<div class="topbar">
  <div>
    <h1>⚡ JVT Report — eFUSE Write-Code Trace</h1>
    <div class="subtitle">{csv_name} &nbsp;·&nbsp; generated {gen_ts}</div>
  </div>
  <div class="stats">
    <div class="stat"><div class="n">{total}</div><div class="l">entries</div></div>
    <div class="stat"><div class="n">{unique_tml}</div><div class="l">TML files</div></div>
    <div class="stat"><div class="n">{with_lim}</div><div class="l">with limits</div></div>
    <div class="stat"><div class="n">{total - with_lim}</div><div class="l">no limits</div></div>
  </div>
</div>

<div class="toolbar">
  <input id="search" type="text" placeholder="🔍  Search descriptor / class / trace …" oninput="applyFilters()">
  <label class="filter-control">类别
    <select id="rootFilter" onchange="applyFilters()">
      <option value="ALL">All</option><option value="MEAS">MEAS</option>
      <option value="CONST">CONST</option><option value="TPVAR">TPVAR</option>
      <option value="HW">HW</option><option value="FIELD">FIELD</option>
      <option value="UNKNOWN">UNKNOWN</option>
    </select>
  </label>
  <button class="btn" onclick="expandAll()">Expand All</button>
  <button class="btn" onclick="collapseAll()">Collapse All</button>
</div>

<div class="main" id="main">
{''.join(sections_html)}
</div>

<script>
function toggleGroup(hdr) {{
  hdr.classList.toggle('collapsed');
  const body = hdr.nextElementSibling;
  body.classList.toggle('collapsed');
}}

function toggleEntry(hdr) {{
  hdr.classList.toggle('open');
  const body = hdr.nextElementSibling;
  body.classList.toggle('open');
}}

function switchView(event, button, view) {{
  event.stopPropagation();
  const body = button.closest('.entry-body');
  body.querySelectorAll('.view-tab').forEach(tab => tab.classList.toggle('active', tab === button));
  body.querySelector('.flow-panel').classList.toggle('active', view === 'flow');
  body.querySelector('.deps-panel').classList.toggle('active', view === 'deps');
}}

function applyFilters() {{
  const q = document.getElementById('search').value.trim().toLowerCase();
  const activeFilter = document.getElementById('rootFilter').value;
  document.querySelectorAll('.tml-group').forEach(grp => {{
    let grpVisible = false;
    grp.querySelectorAll('.entry').forEach(entry => {{
      const roots = (entry.dataset.roots || '').toLowerCase();
      const desc  = (entry.dataset.desc  || '').toLowerCase();
      const text  = (entry.textContent || '').toLowerCase();
      const rootOk = activeFilter === 'ALL' || roots.includes(activeFilter.toLowerCase());
      const searchOk = !q || desc.includes(q) || text.includes(q);
      const visible = rootOk && searchOk;
      entry.classList.toggle('hidden', !visible);
      if (visible) grpVisible = true;
    }});
    grp.classList.toggle('hidden', !grpVisible);
  }});
}}

const categoryNames = {{
  MEAS: '测量值', TPVAR: '测试程序变量', HW: '硬件/eFUSE', IN: '输入参数',
  FIELD: '类字段', CALL: '外部调用', CONST: '常量', UNKNOWN: '未解析',
  UNCLASSIFIED: '关联变量'
}};

function clearVariableSelection(entry) {{
  entry.querySelectorAll('.var-token.var-selected').forEach(token =>
    token.classList.remove('var-selected'));
  entry.querySelectorAll('.flow-node.var-linked-node').forEach(node =>
    node.classList.remove('var-linked-node'));
  delete entry.dataset.selectedVar;
  const inspector = entry.querySelector('.variable-inspector');
  if (inspector) inspector.textContent = '选择变量以高亮其定义和引用';
}}

function selectVariable(event, token) {{
  event.stopPropagation();
  const entry = token.closest('.entry');
  if (!entry) return;
  const name = token.dataset.var || '';
  const wasSelected = entry.dataset.selectedVar === name;
  clearVariableSelection(entry);
  if (wasSelected) return;
  entry.dataset.selectedVar = name;
  const matches = Array.from(entry.querySelectorAll('.var-token'))
    .filter(item => item.dataset.var === name);
  const linkedNodes = new Set();
  matches.forEach(item => {{
    item.classList.add('var-selected');
    const node = item.closest('.flow-node');
    if (node) linkedNodes.add(node);
  }});
  linkedNodes.forEach(node => node.classList.add('var-linked-node'));
  const definitions = matches.filter(item => item.classList.contains('definition')).length;
  const category = categoryNames[token.dataset.category] || token.dataset.category || '关联变量';
  const inspector = entry.querySelector('.variable-inspector');
  if (inspector) {{
    inspector.textContent = `变量：${{name}} ｜ 类别：${{category}} ｜ ` +
      `定义 ${{definitions}} ｜ 引用 ${{Math.max(0, matches.length - definitions)}}`;
  }}
}}

function expandAll() {{
  document.querySelectorAll('.tml-hdr').forEach(h => {{
    h.classList.remove('collapsed');
    h.nextElementSibling.classList.remove('collapsed');
  }});
  document.querySelectorAll('.entry-hdr').forEach(h => {{
    h.classList.add('open');
    h.nextElementSibling.classList.add('open');
  }});
}}

function collapseAll() {{
  document.querySelectorAll('.entry-hdr').forEach(h => {{
    h.classList.remove('open');
    h.nextElementSibling.classList.remove('open');
  }});
}}

// start with all entry bodies collapsed
collapseAll();
</script>
</body>
</html>"""


def main():
    ap = argparse.ArgumentParser(description="Generate HTML report from judge_trace CSV.")
    ap.add_argument("csv", help="Path to judge_trace_*.csv")
    ap.add_argument("--out", help="Output HTML path (default: alongside the CSV)")
    args = ap.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.exists():
        sys.exit(f"ERROR: not found: {csv_path}")

    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    if not rows:
        sys.exit("ERROR: CSV is empty.")

    out_path = Path(args.out) if args.out else csv_path.with_suffix(".html")
    html_content = generate(rows, csv_path)
    out_path.write_text(html_content, encoding="utf-8")
    print(f"[JVT-HTML] {len(rows)} entries → {out_path}")


if __name__ == "__main__":
    main()
