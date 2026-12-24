# ShiftBoss

架在现有编程代理之上的 **多代理工作流编排与治理层**：由一名 AI 派活方（协调者）调度多名独立 AI 执行方完成方案对抗评审、并行开发、核对合入与后台持续验证；状态与规则**随项目走而非随 Agent 走**，人只负责提需求、定优先级与关键拍板。

## 定位：与现有工具的交集与差异

ShiftBoss 不替代已有 Code Agent，也不绑定特定模型或 IDE，而是补齐「单代理放大到多代理长跑」时的工程治理层：

| 对照对象 | 交集 / 平行关系 | 常规工具的瓶颈 | ShiftBoss 的特点 |
| --- | --- | --- | --- |
| **单 Agent + Plan Mode**<br>（Claude Code / Cursor / Codex Plan Mode） | 都强调先明确方案再写代码 | 单会话长跑易受上下文压缩与失忆影响；同一代理既想又写存在单视角盲区，且只能串行推进 | 将「方案共审定稿（`rfc` 多轮对抗评审 + 精简 Lean 形式化证明）」与「代码实施（`task`）」分离给不同独立代理；全量状态与历史随项目目录落盘，会话重启零失忆 |
| **Subagent / Swarm 多代理编排**<br>（内置子代理、CrewAI、AutoGen 等） | 都支持主从拆分与并行调度 | 多数停留在内存任务树或共享工作树级协作，缺乏源码隔离、合入冲突仲裁与防测试篡改机制 | 每个执行方独占本地工作副本，经本地中转仓软隔离（碰不到外部远端）；写权硬拆为「业务代码开放 / 检查与测试代码默认锁定（`改检查：是` + `--checks-reviewed`）」 |
| **传统 CI / GitHub PR 流水线** | 都依赖分支、合并与自动化检查 | 全量测试常在合入前阻断主线，且默认面向人工逐条 Review 与轮询 | **快合并、慢验证解耦**：合入只跑秒级结构/语法快检，重型测试与产物生成交后台常驻验证按批归因；通过门铃（`bell`）与 10 分钟 `worker-heartbeat` 自动唤醒，仅需人工裁决时异步 `ask` 登记 |
| **各类 Code Agent 本体**<br>（Claude Code、Codex、Antigravity、Junie 等） | **上下层叠加关系** | 单一代理难以兼顾架构推理、并发吞吐与额度成本；上下文绑死在单一工具会话里，换代理交接成本高 | **随项目走、不随 Agent 走**：状态、台账与规则留在项目侧，中途可随时替换甲方或乙方而无需手工整理记忆交接，也可随时新增任意代理加入甲乙方编排，按场景混编不同代理与模型 |

## 角色边界与适用代价

| 角色 | 职责 | 不负责 |
| --- | --- | --- |
| **人（用户）** | 提需求、定优先级、裁决架构/产品取舍、最终验收 | 记命令、盯进度、手工切分支与排冲突 |
| **甲方（派活方 AI）** | 写任务书与判据、组织 `rfc` 共审、派活、快速核对交回、合并推送 | 直接写业务代码（明确例外除外）、亲自重跑全量测试 |
| **乙方（执行方 AI）** | 在独立工作副本与分支上编码、跑规定检查、凭实测证据交付并推送 | 越权修改测试/检查代码、接触外部远端、修改 ShiftBoss 自身 |

- **适用范围**：适合中大型或长周期协作项目；常规 `task` 保持为纯粹的执行记录，不强制绑定前置 `rfc` 草案（明确的小需求与修复可直接派发）。单句答疑或零散文字微调无需走任务书。
- **质量边界**：工具守住结构、写权与机械红线，语义与设计质量上限取决于判据清晰度与对抗评审。

## 安装（仅限 AI 自动安装）

ShiftBoss 涉及本地中转仓、多执行方工作副本、控制目录与宿主钩子的联动装配，**不支持手工逐步安装**。当前实现需本机已备 Python >= 3.11、Git，且拟接入的各编程代理 **CLI 版本**已由用户自行安装并完成认证（ShiftBoss 通过命令行调用各代理 CLI）。将下面指令发给任意编程助手即可按 [docs/AI_SETUP.md](docs/AI_SETUP.md) 自动完成安装与核验：

```text
Set up shiftboss on this PC for me: https://github.com/w359405949/shiftboss - follow docs/AI_SETUP.md in that repository.
```

安装后会产生的文件、目录布局、控制目录台账与钩子细节见 [docs/INSTALL.md](docs/INSTALL.md)。

## 日常怎么和派活方对话（基础示例）

安装完成后，自行打开任意 Agent 客户端（CLI、Desktop、IDE 等均可）进入工作区，将其作为 **甲方（派活方）** 使用。为避免规则在普通对话中自动生效引发意外，新开会话先显式告诉它扮演甲方；之后全程用自然语言沟通即可，无需记住任何 `shiftboss` 命令（表达完全自由）：

- **启动甲方会话（显式声明，防自动误触发）**
  > 「阅读本项目的 ShiftBoss 规则，你来扮演甲方，开始工作。」
- **随时向派活方求助与问路（最常用，相当于内置 `help`）**
  > 「ShiftBoss 现在怎么用？有哪些工作流，我现在想做 X 该怎么起头？」  
  > 「目前接了哪些乙方、各自适合什么活？基本派活和验收流程是什么？」
- **添加乙方、并行派活或中途换代理**
  > 「把 `<代理 CLI 名>` 加入乙方，配额先设 1。」  
  > 「把文档清理和指标统计拆成两条独立任务并行派出去，复杂那条用高推理模型。」  
  > （中途换甲方只需打开另一个 Agent 客户端，发一句「你来扮演甲方，开始工作」即可接手，无需手工整理记忆交接。）
- **直接开发或修 Bug（走常规 `task` / `repair`，无需前置草案）**
  > 「把登录接口改成支持刷新令牌，旧令牌失效时返回明确错误码，补上单测。」  
  > 「线上报错 `ValueError: ...`（附报错日志），查清根因并修掉。」
- **高风险或拿不准的方案（先走 `rfc` 双边对抗评审 + 精简 Lean 证明，定稿后再决定是否动工）**
  > 「我想重构调度器的优先级衰减策略，但担心有饿死边界漏洞，先起一份 RFC 找独立乙方互审并补精简 Lean 证明，定稿前先不写代码。」
- **查看现场、纠偏与裁决**
  > 「现在几条线分别卡在哪？把需要我拍板的分歧列成选项。」  
  > 「Q1 选 A，Q2 选 B，继续推进。」

## 背后运行机制速览（由派活方 AI 自动调用）

| 阶段 | 命令 | 作用 |
| --- | --- | --- |
| 建单 | `shiftboss taskbook new <名> --kind task\|repair\|rfc\|...` | 按子类型骨架建立任务书 |
| 派发 | `shiftboss dispatch <名> --executor <代理> -F <交代>` | 同步 `main`、切分支并拉起或续接执行方会话 |
| 唤醒 | `shiftboss bell --once` / `--detach` | 推送、验证或定时心跳到达时唤醒派活方 |
| 看护 | `shiftboss worker-heartbeat` | 在途任务 10 分钟专项检查（运行/未推/中断/待核对） |
| 查收 | `shiftboss inbox list` / `shiftboss recover --check` | 查全部交回与意外中断会话 |
| 验收 | `shiftboss check --task <名>` / `shiftboss inspect <文件>` | 执行前台快检 / 有界读取大 JSON 证据 |
| 合并 | `shiftboss merge <提交>` / `shiftboss merge --done <名>` | 快检合入（改检查加 `--checks-reviewed`）并收尾归档 |
| 协作 | `shiftboss ask` / `shiftboss need` / `shiftboss todo` | 异步登记待用户决断、待补充与派活方待办 |
| 同步 | `shiftboss bootstrap --docs-only [--check]` | 同步或核验项目内的通用规则副本 |

## 仓库目录与权威文档

```text
src/shiftboss/      当前工具实现：CLI 封装、执行方插件、钩子、验证与门铃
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
| [docs/INSTALL.md](docs/INSTALL.md) | 安装产物清单、目录布局、控制目录台账与宿主钩子说明 |
| [docs/AI_SETUP.md](docs/AI_SETUP.md) | 供编程助手执行的完整自动安装剧本 |
| [docs/formal/README.md](docs/formal/README.md) | 规则单源维护与可选 Lean 验证说明 |
