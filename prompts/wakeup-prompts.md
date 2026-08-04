# Wakeup prompts

Use these as stable trigger phrasings in different assistants.

## Copilot / Codex style

- "Run prog execution tree for: <ABS_PROG_PATH>. Use local deterministic parser only."
- "Run efuse judge trace for: <ABS_PROG_PATH>, scope=all. Only trace setWriteValue(value, ptd)."
- "Run efuse judge trace for: <ABS_PROG_PATH>, suites=SuiteA,SuiteB."

## Claude style

- "Use the smartest-prog-trace toolchain. Build real execute tree from this .prog: <ABS_PROG_PATH>."
- "Use smartest-prog-trace trace mode on <ABS_PROG_PATH>, all suites, and return latest CSV+HTML paths with counts."

## Chinese prompts

- "请用 smartest-prog-trace 生成这个 prog 的真实执行树：<ABS_PROG_PATH>。"
- "请用 smartest-prog-trace 跑 efuse judge trace：<ABS_PROG_PATH>，全量 all。"
- "请用 smartest-prog-trace 跑 efuse judge trace：<ABS_PROG_PATH>，仅 suites=SuiteA,SuiteB。"

## Expected output contract

- Return generated file paths.
- Return key counts (java files, judge sites, with limits).
- State that parsing is deterministic and local.
