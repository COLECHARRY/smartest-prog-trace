---
name: "efuse-judge-trace"
description: "用于追踪传入 UnisocEfuse.setWriteValue 的 eFUSE code 完整计算过程 / eFUSE calculation trace"
argument-hint: "<Program.prog 绝对路径> [all|逗号分隔的 suite alias]"
agent: "Program Check"
---

Run the deterministic **eFUSE Judge Trace** for the `.prog` path supplied after this slash command.

## 中文说明

用于从真实 Prog 执行树出发，追踪 `UnisocEfuse.getInstance().setWriteValue(...)` 中 eFUSE 写入值的完整计算历史。结果包括赋值、完整 `.set(...)`、循环、条件分支、同文件 helper、roots、limits，以及可点击变量联动的 HTML。

## 使用指南

```text
/efuse-judge-trace C:\program\src\tps\Program.prog all
/efuse-judge-trace C:\program\src\tps\Program.prog DCDC,TYPEC,LDO
```

- `all` 扫描真实执行树中的所有 suite。
- 也可提供逗号分隔的已执行 suite alias。
- setup-only 或不存在的 alias 会报告为未解析，不会偷偷扫描对应 Java。
- 输出 CSV 和 HTML 到 `outputFiles/judge-trace/<prog-name>/`。

## Input

- The first argument after `/efuse-judge-trace` is the absolute `.prog` path.
- An optional second argument is either `all` or a comma-separated list of executed suite aliases.
- If the `.prog` path is missing, ask only for that path and stop.
- If scope is omitted, default to `all`.
- Do not invent, shorten, or substitute paths or suite aliases.

## Required workflow

1. Start with `[MODE: ANALYSIS]`.
2. Run only eFUSE Judge Trace. Do **not** run code-review Categories A–I.
3. Use [judge_trace.py](../tools/judge-trace/judge_trace.py), which reuses the corrected real execution tree from [prog_dep_tree.py](../tools/prog-dep-tree/prog_dep_tree.py).
4. Scope Java files only through suite/flow aliases actually called from `.flow` `execute { ... }` blocks. Never include setup-only definitions.
5. Trace only `UnisocEfuse.getInstance().setWriteValue(..., value, descriptor)` calls that carry an explicit `IParametricTestDescriptor` argument.
6. Record the complete calculation history without evaluating values:
   - ordinary assignments;
   - complete `.set(...)` calls;
   - `for`, enhanced-for, `if`, `else if`, and `else` control context;
   - same-file helper calls and overload selection when statically provable;
   - roots and limits.
7. Generate both CSV and self-contained HTML under `outputFiles/judge-trace/<prog-name>/`.
8. Keep the target program repository read-only. The local Python scripts are the source of truth; do not hand-trace private source with LLM inference.

## Scope selection

- For `all`, run all suites reachable through the real execute tree.
- For a suite list, first resolve the executed suite aliases and run only exact matching aliases.
- Reject requested aliases that are setup-only or absent from the real execute tree; list them as unresolved instead of silently scanning their Java files.

## Validation

Before reporting success:

- Confirm CSV and HTML both exist.
- Report executed Java-file count, eFUSE write count, and count with limits.
- Confirm no setup-only suite contributed a row.
- Confirm the HTML contains the Java Source Flow view and variable click/highlight linkage.

## Response

Return concise links to the newest CSV and HTML files and the three counts above. State explicitly that parsing and report generation were performed by deterministic local Python/JavaScript, not by an LLM.
