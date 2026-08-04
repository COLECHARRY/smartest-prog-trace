---
name: "prog-execution-tree"
description: "用于根据 setup 定义和 execute 调用生成真实 Prog 执行树 / Real SmarTest execution tree"
argument-hint: "<Program.prog 绝对路径>"
agent: "Program Check"
---

Generate the **real execution tree** for the `.prog` path supplied after this slash command.

## 中文说明

用于快速确认 `.prog/.flow` 实际执行了哪些 flow 和 suite，以及准确执行顺序。`setup` 只作为定义表；只有 `execute` 中调用的 alias 才进入执行树，setup-only 节点会明确标记但不展开。

## 使用指南

```text
/prog-execution-tree C:\program\src\tps\Program.prog
```

- 输入必须是 `.prog` 的绝对路径。
- 输出 JSON 和 TXT 到 `outputFiles/prog-dep-tree/`。
- 需要 API、FAQ、测试域和完整架构报告时使用 `/pc-prog-architecture`。

## Input

- Treat the text following `/prog-execution-tree` as the absolute `.prog` path.
- If no path was supplied, ask only for that path and stop.
- Do not invent, shorten, or substitute paths.

## Required workflow

1. Start with `[MODE: ANALYSIS]`.
2. Use the deterministic local parser at [prog_dep_tree.py](../tools/prog-dep-tree/prog_dep_tree.py).
3. Run only the prog execution-tree function. Do **not** run the six-step `PROG_ARCHITECTURE` pipeline.
4. Generate both JSON and plain-text tree outputs under `outputFiles/prog-dep-tree/`.
5. Parse each `.flow` with these mandatory semantics:
   - `setup { ... }` only defines suite/flow aliases and targets.
   - `execute { ... }` and its `alias.execute()` calls determine actual execution membership and order.
   - setup-only definitions remain metadata but must not enter `ordered_items`, recurse into child flows, or scope downstream Java files.
   - repeated execute calls remain repeated and preserve source order.
6. Keep the target program repository read-only.

## Validation

Before reporting success:

- Confirm the `.prog` exists.
- Confirm every executed item in `ordered_items` has an alias, target reference, setup line, and execute line.
- Report the count of executed flows, executed suites, and setup-only definitions.
- If a setup-only node is present in `ordered_items`, treat the run as failed.

## Response

Return concise links to the generated JSON and TXT files plus the three counts above. State explicitly that parsing was performed by the local Python script, not by LLM inference.
