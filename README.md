# smartest-prog-trace

English | [简体中文](README.zh-CN.md)

Standalone, plug-and-play package for two deterministic SmarTest program analysis tools:

- `prog execution tree` (`.prog` -> executed flow/suite tree)
- `efuse judge trace` (`UnisocEfuse.setWriteValue(..., value, ptd)` value-flow trace)

Both tools are copied from the verified local implementation and run without importing the original repository.

## Folder layout

- `tools/prog-dep-tree/prog_dep_tree.py`
- `tools/judge-trace/judge_trace.py`
- `tools/judge-trace/gen_html_report.py`
- `prompts/prog-execution-tree.prompt.md`
- `prompts/efuse-judge-trace.prompt.md`
- `prompts/wakeup-prompts.md`
- `scripts/run.py`
- `scripts/run.ps1`
- `outputFiles/` (generated reports)

## Dependencies and setup

- Required runtime: Python 3.9+
- Third-party Python dependencies: none currently

Recommended one-command setup:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## Quick start

From this folder:

```powershell
python scripts/run.py tree "C:/path/to/Program.prog"
python scripts/run.py trace "C:/path/to/Program.prog" --all
python scripts/run.py trace "C:/path/to/Program.prog" --suites "DCDC,TYPEC"
```

PowerShell wrapper:

```powershell
./scripts/run.ps1 tree "C:/path/to/Program.prog"
./scripts/run.ps1 trace "C:/path/to/Program.prog" --all
```

## Outputs

- Execution tree:
  - `outputFiles/prog-dep-tree/<prog>_dep_tree.txt`
  - `outputFiles/prog-dep-tree/<prog>_dep_tree.json`
- eFUSE trace:
  - `outputFiles/judge-trace/<prog>/judge_trace_<timestamp>.csv`
  - `outputFiles/judge-trace/<prog>/judge_trace_<timestamp>.html`

## Prompt integration

- Reusable slash prompts are in `prompts/*.prompt.md`.
- Wake phrasing for Codex/Claude/Copilot is in `prompts/wakeup-prompts.md`.
- Install slash prompts into VS Code user prompts:

```powershell
./scripts/install-prompts.ps1
```

- Install the package as a personal Copilot skill payload:

```powershell
./scripts/install-skill.ps1
```

## Notes

- Tools are deterministic local Python scripts (no LLM code-path inference).
- Keep target program repositories read-only when running analysis.
