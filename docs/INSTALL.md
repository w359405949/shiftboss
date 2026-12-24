# ShiftBoss 安装说明与目录布局

ShiftBoss 涉及本地中转仓、多乙方工作副本、控制目录与宿主代理钩子的联动装配，**仅通过 AI 编程助手自动安装**（执行剧本见 [AI_SETUP.md](AI_SETUP.md)）。本文说明**当前实现**的安装前提、会产生哪些文件与目录、各自用途以及核验/清理边界。

## 1. 安装前提与入口

- **当前实现运行环境**：Python >= 3.11、Git。
- **编程代理前提**：
  - **甲方**：用户自行任选一个 Agent 客户端（CLI、Desktop、IDE 等形态均可）；新开会话时显式指示其「扮演甲方开始工作」，避免未授权自动介入。
  - **乙方**：ShiftBoss 通过命令行调用各代理的 **CLI 版本**，拟接入的代理 CLI 需由用户预先自行安装并完成登录认证。
- **安装方式**：将以下指令发给任意编程助手，按提示确认目标项目路径与甲方/乙方组合即可：

```text
Set up shiftboss on this PC for me: https://github.com/w359405949/shiftboss - follow docs/AI_SETUP.md in that repository.
```

- **隔离与随项目绑定**：运行态全部落在目标项目所在工作区（工作区私有入口 `<工作区>/.venv/bin/shiftboss` 与家目录 `<工作区>/<项目>.shiftboss/`），**不写入系统全局 `PATH`**（避免多项目串版本），也不绑定特定 Agent 会话——中途替换甲方/乙方或新增代理可直接复用同一套工作区状态；且不会向任何外部远端推送代码。

## 2. 工作区顶层布局

安装完成后，目标项目所在工作区（项目根的上一级目录）呈如下平级结构：

```text
<工作区>/
├── <项目>/                    # 你的项目仓库（甲方主工作树）
├── shiftboss/                 # ShiftBoss 当前实现源码目录
├── .venv/                     # 工作区私有运行环境（命令入口 .venv/bin/shiftboss）
├── <项目>.shiftboss/          # ShiftBoss 运行时家目录（不入项目版本库）
└── .claude/settings.json      # 甲方宿主钩子（Claude Code；Antigravity 为 .agents/hooks.json）
```

## 3. 项目仓库内新增的文件（进入项目 Git）

| 路径 | 写入方 | 用途 |
| --- | --- | --- |
| `<项目>/shiftboss.toml` | 安装 / 甲方 | 项目级配置：默认乙方、快速检查命令（`[merge] fast_commands`）、检查代码路径、常驻验证开关等（详见 [DESIGN.md](../DESIGN.md)） |
| `<项目>/shiftboss/*.md`<br>`<项目>/shiftboss/templates/` | `shiftboss bootstrap`（只读副本） | 从包内同步的通用工作流规则与任务书骨架；包升级后用 `shiftboss bootstrap --docs-only` 同步，不在项目内直接手改 |
| `<项目>/shiftboss/plans/<任务名>/` | 甲方 / 乙方 | 在办任务书目录（`meta.json`、`contract.md`、`rounds.md`、`delivery.md`，`rfc` 另含 `draft.md`、`proof.lean`） |
| `<项目>/shiftboss/plans/archive/` | `shiftboss merge --done` | 已完结任务书与 `rfc` 的完整历史归档 |
| `<项目>/.git/hooks/pre-commit` | `shiftboss init`（不入 Git） | 本地提交前快检守卫：校验暂存源码语法与任务书登记的快速检查 |

## 4. 家目录 `<项目>.shiftboss/` 内部结构（不入 Git）

家目录承载本地中转、并发副本与甲方私有状态，完全隔离在项目仓库之外：

```text
<项目>.shiftboss/
├── hub.git/                   # 本地 bare 中转仓库（含 pre-receive 推送守卫）
├── <乙方><序号>/            # 各乙方独占的本地 Git 工作副本（如 codex1/、agy1/）
├── verify/                    # 常驻验证独立工作副本（开启 verify 时使用）
├── out/                       # 可重建输出与跨线复核原件（out/tasks/<任务名>/ 等，归档可清）
└── control/                   # 甲方私有控制目录（乙方不可写）
```

### 4.1 关键组件职责

- **`hub.git/`（软隔离核心）**：所有乙方副本的 `origin` 指向此本地 bare 仓，乙方碰不到项目的真实外部远端。内置 `pre-receive` 钩子在推送时自动拦截三类违规：与 `main` 存在合并冲突、未声明「改检查：是」却修改检查/测试代码、未走合法任务书流程的非法写入。
- **`<乙方><序号>/`（并发隔离）**：每份在办任务书独占一个副本，彼此分支和工作树完全独立，避免多代理互相踩文件。
- **`out/`（证据与临时产物）**：存放跨副本复核日志、比对结果与常驻验证产物；不进 Git，任务归档或停写后可安全清理。

### 4.2 控制目录 `control/` 核心文件

| 文件 / 目录 | 维护方 | 用途 |
| --- | --- | --- |
| `BRIEF.md` | `shiftboss brief` / 回复结束钩子 | 最新完整简报（跨 CLI 统一文件兜底） |
| `PHASE.md` | 甲方 | 当前项目阶段目标与交付进度摘要 |
| `EXECUTORS.md` | 甲方 | 已接入乙方的能力、已知风险与适用分工 |
| `quota.json` | 甲方 | 各乙方允许同时运行的副本配额上限 |
| `sessions.json` | `dispatch` / `merge` | 任务书与乙方会话 ID、分支、副本绑定台账 |
| `decisions.json` / `todo.json` | `ask` / `need` / `todo` | 异步登记的待用户决断、待补充与甲方待办 |
| `mistakes.md` | 甲方 | 错题本（验收与流程差错记录，规则化后移入 `mistakes-archive/`） |
| `bell.log` / `bell-state.json` / `bell.log.read` | `hub` 钩子 / `bell` | 推送、验证与定时心跳事件队列及读取游标 |
| `dispatcher.json` | 宿主钩子 | 当前持有派活权的甲方会话标识（防多会话并发打架） |
| `auto-recover.log` / `workers/` | `recover` / `dispatch` | 乙方进程拉起、中断恢复与心跳状态记录 |
| `codex-home/` | `dispatch`（使用 Codex 时） | 乙方共享的隔离配置目录（不复制甲方会话与钩子） |

## 5. 宿主生命周期钩子

安装时按所用甲方宿主（如 Claude Code 的 `.claude/settings.json` 或 Antigravity 的 `.agents/hooks.json`）挂载一组轻量钩子，用于自动化约束甲方行为：

| 钩子时机 | 作用 |
| --- | --- |
| **用户发话时**（`UserPromptSubmit`） | 自动认领当前会话为唯一甲方，拒绝旧会话误派/误合 |
| **调用命令前**（`PreToolUse`） | 拦截甲方轮询乙方进程、直接跑全量测试套件、或把 `bell`/`merge` 混入复合命令链 |
| **回复结束时**（`Stop` / `PostInvocation`） | 原子刷新 `control/BRIEF.md`，有未处理「该你处理」事项时提醒 |
| **会话恢复时**（`SessionStart`） | 触发 `recover` 检查并接回意外中断的乙方会话 |

## 6. 日常核验、同步与卸载边界

- **只读体检**：在项目根运行 `../.venv/bin/shiftboss bootstrap --check`（核验家目录、副本、钩子与规则文档完整性）。
- **同步文档**：升级 `shiftboss/` 包后，在项目根运行 `../.venv/bin/shiftboss bootstrap --docs-only` 同步最新通用规则，并用 `--docs-only --check` 校验一致。
- **卸载 / 清理**：删除 `<工作区>/.venv/`、`<工作区>/<项目>.shiftboss/`、`<工作区>/shiftboss/` 与宿主钩子条目即可彻底移除运行态，不会破坏项目原有代码与 Git 历史（项目内的 `shiftboss/plans/archive/` 可按需保留作历史记录或移除）。
