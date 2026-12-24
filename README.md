# ShiftBoss

面向多 AI 编程代理协作的 **Git 原生工作流编排工具**：由一名 AI 派活方（协调者）调度多名独立 AI 执行方轮班/并行开发、对抗评审与持续集成，人只负责提需求、定优先级与关键取舍。

> **人只需手工执行一次 `shiftboss init`。** 其余调度、派发、核对、合并与恢复命令全部由派活方（AI）调用。

## 用途

- **多代理持续开发**：把需求拆成独立任务书（`task` / `repair` / `sweep` / `perf`），交由多个独立工作副本并行或轮班推进。
- **方案对抗评审（`rfc`）**：对高风险或尚不成熟的架构想法，在动工前通过甲方起草 + 独立乙方多轮对抗共审 + 精简 Lean 形式化证明完成定稿，消除单边盲区。
- **无人值守交付与巡检**：结合事件门铃（`bell`）、在途乙方专项心跳（`worker-heartbeat`）与后台常驻验证（`verify`），实现长周期无人值守推进。

## 核心优点

1. **状态全由 Git 现算，免疫上下文压缩与中断**：在办状态、交回记录与推进进度全部来自任务书目录、分支与提交，不依赖 AI 会话记忆；断线或压缩后直接恢复现场。
2. **方案确认与执行记录解耦**：复杂设计先走 `rfc` 多轮共审并沉淀为项目正式 RFC；常规 `task` 任务书纯粹作为执行与验收记录（不强制绑定前置草案，明确的需求与修复可直接派发）。
3. **写权分层与防篡改守卫**：执行方只在本地独立副本与中转 bare 仓（`hub.git`）内工作，碰不到远端仓库；业务代码开放并发修改，检查脚本、测试与基线默认锁定，仅允许显式声明「改检查：是」并经人工复核（`--checks-reviewed`）后合入。
4. **快合并、慢验证彻底解耦**：合入路径只执行秒级语法与结构快检，全量测试、产物生成与重度巡检交给后台常驻验证按批执行与归因，主线不因等测试停顿。
5. **事件驱动与轻量看护，零人工轮询**：分支推送与验证结果通过门铃唤醒派活方；在途任务搭配 10 分钟 `worker-heartbeat` 专查卡死、做完未推或意外中断；需用户拍板的事项用 `shiftboss ask` 异步登记，不阻塞其余主线。
6. **多代理适配、项目无关、轻量依赖**：通过执行方插件适配多种编程代理（Claude Code、Codex、Antigravity、Junie 等）；纯 Python 工具（无需安装 Lean 运行时）；通用规范严格剥离具体业务领域，项目专有规则仅通过接口指向各项目文档。

## 角色边界

| 角色 | 职责 | 不负责 |
| --- | --- | --- |
| **人（用户）** | 提需求、定优先级、裁决架构/产品取舍、最终验收 | 日常派活、盯进度、手工同步分支 |
| **甲方（派活方 AI）** | 写任务书与判据、调度执行方、快速核对交回、合并推送、维护规则与工具 | 直接写业务代码（明确例外除外）、亲自重跑全量测试 |
| **乙方（执行方 AI）** | 在独立工作副本与分支上写代码、跑规定检查、按实测证据交付并推送 | 越权改测试/检查代码、碰外部远端、修改 ShiftBoss 自身 |

## 适用边界与代价

- 适合中大型或长周期协作项目；单句答疑或零散文字微调无需走任务书流程。
- 交付质量上限取决于判据的清晰度与项目自动检查覆盖面；工具守住结构与机械红线，语义把关仍由派活方与对抗评审承担。
- 需为每个并发执行方维护独立本地工作副本（由 `shiftboss init` 一次性建立）。

## 快速开始

### 环境要求

- Python >= 3.11 与 Git。
- 自行安装并登录所用 AI 代理（Claude Code、Codex、Antigravity、Junie 等）；不限 IDE 或终端。

### 方式一：让 AI 自动安装

将下面指令发给任意编程助手，它会按 [docs/AI_SETUP.md](docs/AI_SETUP.md) 询问项目路径与代理组合并完成配置：

```text
Set up shiftboss on this PC for me: https://github.com/w359405949/shiftboss - follow docs/AI_SETUP.md in that repository.
```

### 方式二：手动安装与初始化

```bash
# 1. 在本仓库根目录以可编辑模式安装
pip install -e .

# 2. 在目标项目根目录初始化（唯一需要人手工执行的项目级命令）
cd /path/to/your-project
shiftboss init
```

`shiftboss init` 会将只读流程规则装入项目的 `shiftboss/` 目录，并在项目旁创建家目录 `<项目>.shiftboss/`（含 `hub.git` 中转仓、`control/` 控制目录、执行方工作副本与验证工作区），同时读取项目根目录的 `shiftboss.toml`（配置细则见 [DESIGN.md](DESIGN.md)）。

## 核心命令速览（由派活方 AI 调用）

所有命令均在目标项目工作树内运行：

| 阶段 | 命令 | 用途 |
| --- | --- | --- |
| 建单 | `shiftboss taskbook new <名> --kind task\|repair\|rfc\|...` | 按子类型骨架建立任务书 |
| 派发 | `shiftboss dispatch <名> --executor <代理> -F <交代文件>` | 切分支、同步 `main` 并拉起/续接执行方会话 |
| 监听 | `shiftboss bell --once` / `--detach` | 推送、验证或定时心跳唤醒派活方 |
| 看护 | `shiftboss worker-heartbeat` | 10 分钟专项检查在途乙方状态（运行/未推/中断/待核对） |
| 查收 | `shiftboss inbox list` / `shiftboss recover --check` | 查全部交回与意外中断会话 |
| 验收 | `shiftboss check --task <名>` / `shiftboss inspect <文件>` | 执行前台快检 / 有界读取大 JSON 原件 |
| 合并 | `shiftboss merge <提交>` / `shiftboss merge --done <名>` | 快检合入（改检查加 `--checks-reviewed`）并收尾归档 |
| 决策 | `shiftboss ask` / `shiftboss need` / `shiftboss todo` | 异步登记待用户决断、待补充与派活方待办 |
| 同步 | `shiftboss bootstrap --docs-only [--check]` | 同步或核验项目内的 ShiftBoss 通用文档副本 |

完整子命令参数运行 `shiftboss <子命令> --help`。

## 仓库目录与权威文档

```text
src/shiftboss/      包源码：CLI 命令、执行方插件、钩子、验证与门铃
src/shiftboss/docs/ 通用流程规则与任务书模板（装入项目的只读源）
tools/formal/       核心工作流规则单源（Rules.lean）与 Markdown 导出脚本
tests/              单元测试（含规则单源与钩子契约测试）
DESIGN.md           架构与配置设计说明
```

| 文档 | 内容 |
| --- | --- |
| [src/shiftboss/docs/README.md](src/shiftboss/docs/README.md) | 派活方与执行方核心工作流规则（由 [Rules.lean](tools/formal/Rules.lean) 单源导出） |
| [src/shiftboss/docs/OPERATIONS.md](src/shiftboss/docs/OPERATIONS.md) | 工具入口、CLI 参数、通用开发约束、写法与沟通协议 |
| [src/shiftboss/docs/TEMPLATE.md](src/shiftboss/docs/TEMPLATE.md) | 任务书子类型、`meta.json` 字段与合同写作规范 |
| [src/shiftboss/docs/DONE.md](src/shiftboss/docs/DONE.md) | 五档完成标准与执行方段内边界 |
| [docs/formal/README.md](docs/formal/README.md) | 规则单源维护与可选 Lean 验证说明 |
