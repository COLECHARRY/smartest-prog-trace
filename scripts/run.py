#!/usr/bin/env python3
"""Unified runner for smartest-prog-trace tools."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TREE_TOOL = ROOT / "tools" / "prog-dep-tree" / "prog_dep_tree.py"
TRACE_TOOL = ROOT / "tools" / "judge-trace" / "judge_trace.py"


def _run(cmd: list[str]) -> int:
    proc = subprocess.run(cmd, cwd=ROOT)
    return int(proc.returncode)


def run_tree(args: argparse.Namespace) -> int:
    cmd = [sys.executable, str(TREE_TOOL), args.prog]
    if args.project_root:
        cmd += ["--project-root", args.project_root]
    if args.no_color:
        cmd.append("--no-color")

    # Always generate both text and json outputs for portability.
    rc_txt = _run(cmd)
    rc_json = _run(cmd + ["--json"])
    return 0 if rc_txt == 0 and rc_json == 0 else 1


def run_trace(args: argparse.Namespace) -> int:
    cmd = [sys.executable, str(TRACE_TOOL), args.prog]
    if args.project_root:
        cmd += ["--project-root", args.project_root]
    if args.max_depth is not None:
        cmd += ["--max-depth", str(args.max_depth)]

    if args.list_suites:
        cmd.append("--list-suites")
    elif args.all:
        cmd.append("--all")
    elif args.suites:
        cmd += ["--suites", args.suites]
    else:
        # Safe default mirrors product behavior.
        cmd.append("--all")

    if args.stdout:
        cmd.append("--stdout")

    return _run(cmd)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="smartest-prog-trace unified runner")
    sub = parser.add_subparsers(dest="command", required=True)

    tree = sub.add_parser("tree", help="Generate real execution tree (TXT + JSON)")
    tree.add_argument("prog", help="Absolute path to .prog")
    tree.add_argument("--project-root", help="Optional project root override")
    tree.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    tree.set_defaults(func=run_tree)

    trace = sub.add_parser("trace", help="Run efuse judge trace")
    trace.add_argument("prog", help="Absolute path to .prog")
    trace.add_argument("--project-root", help="Optional project root override")
    trace.add_argument("--list-suites", action="store_true", help="List suites only")
    trace.add_argument("--all", action="store_true", help="Trace all execute-reachable suites")
    trace.add_argument("--suites", help="Comma-separated suite aliases")
    trace.add_argument("--stdout", action="store_true", help="Print summary table")
    trace.add_argument("--max-depth", type=int, default=50, help="Trace recursion depth")
    trace.set_defaults(func=run_trace)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
