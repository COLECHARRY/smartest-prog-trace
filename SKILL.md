# smartest-prog-trace skill

Use this skill to run deterministic local analysis for:

- Real execution tree extraction from `.prog` / `.flow`
- eFUSE write-value trace for `UnisocEfuse.setWriteValue(..., value, ptd)`

## Triggers

- "prog execution tree"
- "real execute tree"
- "efuse trace"
- "judge trace"
- "setWriteValue value chain"

## Required behavior

1. Never infer private source behavior with an LLM.
2. Always run local scripts and report generated file paths.
3. Treat setup definitions and execute calls with two-phase semantics.
4. For trace mode, scope Java files from execute-reachable suites only.

## Commands

```powershell
python scripts/run.py tree "<ABS_PROG_PATH>"
python scripts/run.py trace "<ABS_PROG_PATH>" --all
python scripts/run.py trace "<ABS_PROG_PATH>" --suites "SuiteA,SuiteB"
```

## Deliverables

- Tree mode: TXT + JSON under `outputFiles/prog-dep-tree/`
- Trace mode: CSV + HTML under `outputFiles/judge-trace/<prog>/`
