# smartest-prog-trace

[English](README.md) | 简体中文

这是一个可独立使用、开箱即用的 SmarTest 程序分析工具包，包含两个确定性分析工具：

- `prog execution tree`（`.prog` -> 实际执行流程/测试套树）
- `efuse judge trace`（`UnisocEfuse.setWriteValue(..., value, ptd)` 的 value 流向追踪）

两个工具都来自已验证的本地实现，可独立运行，不依赖原始仓库。

## 目录结构

- `tools/prog-dep-tree/prog_dep_tree.py`
- `tools/judge-trace/judge_trace.py`
- `tools/judge-trace/gen_html_report.py`
- `prompts/prog-execution-tree.prompt.md`
- `prompts/efuse-judge-trace.prompt.md`
- `prompts/wakeup-prompts.md`
- `scripts/run.py`
- `scripts/run.ps1`
- `outputFiles/`（生成的报告）

## 依赖与安装

- 运行环境要求：Python 3.9+
- 当前三方依赖：无（仅使用 Python 标准库）

推荐一键初始化：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## 快速开始

在当前目录执行：

```powershell
python scripts/run.py tree "C:/path/to/Program.prog"
python scripts/run.py trace "C:/path/to/Program.prog" --all
python scripts/run.py trace "C:/path/to/Program.prog" --suites "DCDC,TYPEC"
```

PowerShell 包装脚本：

```powershell
./scripts/run.ps1 tree "C:/path/to/Program.prog"
./scripts/run.ps1 trace "C:/path/to/Program.prog" --all
```

## 输出结果

- 执行树：
  - `outputFiles/prog-dep-tree/<prog>_dep_tree.txt`
  - `outputFiles/prog-dep-tree/<prog>_dep_tree.json`
- eFUSE 追踪：
  - `outputFiles/judge-trace/<prog>/judge_trace_<timestamp>.csv`
  - `outputFiles/judge-trace/<prog>/judge_trace_<timestamp>.html`

## Prompt 集成

- 可复用的 slash prompt 在 `prompts/*.prompt.md`
- Codex/Claude/Copilot 唤醒话术在 `prompts/wakeup-prompts.md`
- 将 slash prompt 安装到 VS Code 用户 prompt 目录：

```powershell
./scripts/install-prompts.ps1
```

- 将该工具包安装为个人 Copilot skill 载荷：

```powershell
./scripts/install-skill.ps1
```

## 说明

- 工具是确定性的本地 Python 脚本（不走 LLM 代码路径推断）。
- 运行分析时，建议将目标程序仓库保持为只读。
