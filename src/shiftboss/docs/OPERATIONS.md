# ShiftBoss 日常操作与参考手册

本文档独立维护 ShiftBoss 的工具入口、目录布局、日常命令参数、通用开发约束与文档写法，不纳入 Lean 形式化模型。工作流的身份定位、双方职责、权限边界与行为准则由 [README.md](README.md)（源在 `tools/formal/Rules.lean`）统一规定。

## 0. 工具与目录

本目录由 `shiftboss` 包安装进项目顶层 `shiftboss/`，不在此处修改（同目录的 `plans/` 是任务书，不属于装入的文件）；改动在包内 `docs/` 做，`shiftboss bootstrap` 同步，`--check` 报出不一致。
项目专有的约定（架构依据、术语、测试目录、证据目录、完成标准的不放松清单）见项目 `README.md` 指向的项目文档；文档写法见本文第 7 节。
只同步本目录文档用 `shiftboss bootstrap --docs-only`；核对用 `--docs-only --check`。此模式不准备副本、不改配额、远端或钩子，不能与 `--copies`、`--executor` 同用。
家目录：项目旁的 `<项目名>.shiftboss/`（`shiftboss.toml` 的 `copies_dir` 可改），放 bare 仓库 `hub.git`、全部执行方副本（`<执行方><序号>`）与验证工作区 `verify/`。
控制目录：家目录下的 `control/`（`shiftboss.toml` 的 `control_dir` 可改），存放私有文档、任务台账、配额、门铃和已结算验证报告。Codex 执行方共用其中 `codex-home/` 的配置、会话与记忆。修复与分诊线按合同读所需的报告和原件。

可重建输出放在各工作副本的 `out/<任务书名>/`，跨副本交回或复核的回显、截图、探测记录、构建中间产物和比对结果放在家目录的 `out/tasks/<任务书名>/`。交回记录给出源码或发布提交、命令和输出路径。共用输出目录还包含 `out/verification/`、`out/patrol/` 和 `out/generation-checks/`。任务归档时回收本线输出；停写后可以整目录清理，清理后缺失的原件按原命令重生成。已结算的退出码和红项仍从控制台账读取。

| 入口 | 用途 |
| --- | --- |
| [`TEMPLATE.md`](TEMPLATE.md)、[`templates/`](templates/) | 任务书格式与各子类型骨架 |
| [`DONE.md`](DONE.md) | 完成标准：段内能做什么、怎么算做成 |
| [`RECOVERY.md`](RECOVERY.md) | 派活方会话恢复与防重复执行说明 |
| `shiftboss taskbook` | 建、查、迁移任务书；任务书结构只由它解析 |
| `shiftboss dispatch` | 派活、写入交代、关会话、设配额 |
| `shiftboss inbox` | 各线状态与验证状态的唯一来源 |
| `shiftboss inspect` | 有界查看 JSON；按真实 command/case 定位验证阶段，不按旧 gate 序号猜测 |
| `shiftboss merge` | 合并；`--done` 关会话并归档 |
| `shiftboss verify` | 常驻验证：生成、全量测试、打包、归因、报红 |
| `shiftboss recover` | 拉起进程退出或结构化错误中断的线；`--check` 只报告，派活方会话恢复时由钩子跑 |
| `shiftboss bell` | 推送通知 |
| `shiftboss bootstrap` | 准备 bare、工作副本、钩子与本目录文档 |
| `shiftboss regen` | 按阶段生成：只跑输入改动的阶段及其下游，`--full` 为完整生成；产物名单由生产端经 `shiftboss.outputs` 声明 |

## 命令与配置参考

下列细则对应 [README.md](README.md) 中各条款的工具用法与配置项。

### 任务书列表格输入（对应 README 1.1 第 4 条）

`taskbook set` 的列表格（写入范围、派发前置、合入前置、快速检查）接受 JSON 字符串数组，或逗号、顿号、空白分隔的文本；路径含空格时用 JSON。坏 JSON、非字符串或空项在写入前拒绝。

### 门铃监听命令（对应 README 3.0 第 2 条）

- Codex TUI：以 `shiftboss bell --detach --ignore-green --heartbeat-minutes 50` 后台持续监听，响铃时经甲方自身的 `CODEX_HOME` 定向投递到甲方会话。
- Antigravity CLI（`agy`）：以 `run_command` 单独挂一条后台命令 `shiftboss bell --once --ignore-green --heartbeat-minutes 50`（`WaitMsBeforeAsync=500`、`IsDaemon=false`）；响铃或心跳时退出并由后台任务完成事件自动唤醒，处理完当轮事项后按 `.read` 游标重挂。
- 支持流式监听的宿主（如 Claude Code 的 Monitor）：以 `shiftboss bell --ignore-green --heartbeat-minutes 50` 持续接收、每行一条事件，监听到期即重挂。
- 其余宿主：以 `shiftboss bell --ignore-green --heartbeat-minutes 50` 单独作一条持续后台命令（时限 6 小时）。
- 心跳固定每 50 分钟一次，不因分支推送、自动合入或其他通知顺延；持续监听每次响铃后继续运行，不需要重挂；进程意外退出才恢复监听；只需事件通知时心跳设为 0。

### 简报与合并待办命令（对应 README 3.0 第 5 条）

- 简报有两处出口：一是控制目录 `BRIEF.md`（所有 CLI 每次运行 `shiftboss brief` 或触发回复结束钩子时均原子落盘，作为统一兜底记录）；二是 CLI 终端输出（支持展示钩子 `systemMessage` 的宿主在每次回复结束时直接显示，不支持展示的宿主如 Antigravity TUI 不强求终端输出）。内容包含在办任务、派活方待办、错题、常驻验证三条支线、棘轮余量、性能、门铃、机器。
- 同一批剩余事项可用一条待办关联多线：`shiftboss todo add "准确剩余与新输入触发条件" --when after:8h --line 任务甲,任务乙`。

### 错题本整理命令（对应 README 3.3 第 4 条）

清单用 `shiftboss mistakes <plan.json>` 核对，显式 `--apply` 才执行；工具要求原件摘要相符、序号逐条唯一覆盖、依据文件存在、未完成项有负责人和完成条件，先保存原文与清单，再整理当前本。

### 检查后台开关与钩子配置（对应 README 3.3c）

以下后台开关同时控制原守卫的前台移出与常驻工具闸登记：

| 守卫 | 项目 `[merge]` 开关 | 独立后台入口 |
| --- | --- | --- |
| 具名导入 | `named_imports_background` | `python -B -m shiftboss.named_imports_check` |
| JS/TS 模块语法 | `source_syntax_background` | `python -B -m shiftboss.source_guards syntax` |
| 对象字面量重复键 | `duplicate_keys_background` | `python -B -m shiftboss.source_guards duplicate-keys` |
| 默认 | 未登记或 `false` | 保留原前台检查 |

后台各自检查 `js_module_prefixes` 内全部 Git 登记模块，保留原语法、运行／类型导出、对象重复键、唯一源、缺源、符号链接与原错误判定；进度只在实际检查完成后报告，不截断清单。JSON/Python 语法仍在前台；新源未执行时仍未验。

- 已获用户批准的固定配置批可在 main 任务输入 `user-approved-*.json` 登记 `runtimePrefixApproval`：schema 为 `shiftboss/approved-runtime-prefix/v1`，列出配置路径、完整文件 SHA256 和精确 prefixes，并保留已答复裁定与逐文件摘要。远端只在候选配置字节一致时受理该运行准备前缀，闸的原脚本与参数仍按原身份检查；分支自行声明、未答复或配置变化均不授权。
- 登记为 `background = true` 的完整检查由常驻验证按批执行。`idle_timeout_seconds = 0` 表示等待真实退出码；省略该字段使用各自执行入口的无输出守卫。
- Git 的 `pre-commit` 检查暂存的 JSON、Python 及配置范围内 JS/TS 的语法与转译，并按任务清单和暂存路径执行已登记的秒级前台快检。正常提交由钩子执行项目快检，遇到失败或未装钩子时可用 `shiftboss check`。正常 `shiftboss merge` 检查合入后的结果，合并事务跳过提交钩子的重复调用。

### 大 JSON 查看命令（对应 README 4.3 第 9 条）

大 JSON 用 `shiftboss inspect <文件> --pointer /result/status` 先取明确字段；字典与数组分开显示类型和长度，不直接打印整段 reasons、state 或未知嵌套对象。它复用项目输出协议读取完整原件、校验引用，只限制显示，默认最多 4000 字节；省略的预览不能充当完整失败集合或通过证据。验证 run 用 `--case resource-contracts` 或 `--script engine/tools/structure-check.mjs` 按实际 command 取阶段；无匹配或不唯一时报错，不套用历史 gate 编号。查看成功不代表验证通过；需要门槛时加例如 `--pointer /returncode --expect-json 0`，不相等退出 1，读取或选择失败退出 2。

## 6. 通用开发约束

各项目沿用；项目只在自身说明里补具体路径与口径。

| 约束 | 规则 | 落实 |
| --- | --- | --- |
| 不减能力、不留兼容 | 改动默认不减少既有能力；靠同一提交把调用方与数据改到新形，不写兼容层、适配层、迁移别名或双写；确需失去的能力逐条列出 | 表头「破坏性」（README 3.2 第 7 条） |
| 环境包安装 | 环境包缺失时提醒用户自行安装；未经用户明确要求，不得在项目或执行副本内安装环境包 | 派活、开发与环境准备 |
| 依赖显式 | 用到的依赖写在自身声明里、经明文接口取得；不靠全局预载、全量登记或调用方顺带准备；缺声明即报错，不静默回退 | 项目登记的显式依赖检查 |
| 修在共用处 | 同类缺陷修在共用部件上，不逐页补丁；改共用部件列出全部使用方 | 合同（TEMPLATE 第 3 节第 13 条） |
| 退化归因 | 修复交回写引入提交与归类：他处改动击穿本处（架构问题）或同一功能内改动失误（执行问题） | 合同（TEMPLATE 第 3 节第 19 条） |
| 检查不由被检者改 | 检查脚本、已登记测试与基线只许表头「改检查：是」的线改；基线只减不增 | 推送守卫、合并检查（DONE 第 2 节） |
| 布局固定 | 页面布局以几何指纹基线固定；基线写权统一用「改检查：是」，实际页面规则照常校验 | 检查写权守卫、页面闸 |
| 写权分类 | 业务代码开放；检查、测试和基线按main任务书「改检查」授权，不逐目录/文件授权 | 共用检查代码分类、推送与合并入口 |
| 生成输入 | 普通开发只交源码；由常驻验证按实际源批量生成并报告失败，不阻断源码合入 | `shiftboss verify`；专项取证许可见 DONE 第 2 节 |
| 页面验收 | 开发线只点名少量路由与交互样本，不跑页面矩阵；全量与影响面由常驻验证核对；未通过的在 main 同负载对照，与 main 相同的认可 | 合同（TEMPLATE 第 3 节第 20 条） |
| 说明的去处 | 机制解释、限制说明、实现取舍与未确认项写进交回；界面只放用户操作所需的名称、值与状态（不可写原因进选择器状态栏），代码注释按本文第 7 节写法 | 合同、派活方合入时核对 |
| 看图 | 布局判据先用页面闸的 JSON（几何、指纹、就绪状态）；截图只在判据需要视觉判断时查看，一轮内集中在末尾看 | 带图会话下一轮开新会话（`shiftboss dispatch`） |
| 共用主机 | 重度验证不放开发线；开发线浏览器核对并发 1；不设全机浏览器名额；耗时不设硬门槛，卡死按无进展判；页面核对、巡检与性能工作让开发线：页面核对前等 1 分钟负载低于 20（最多 60 分钟，仍不满足则与 main 同负载对照），巡检与定时项在高负载或宿主机自动降频时暂停，降频期间中途样本丢弃不入报告 | DONE 第 2 节、常驻验证（`patrol.HIGH_LOAD`、`patrol.CPU_THROTTLE_RATIO`） |
| 快速检查轻量 | 合入时的快速检查单项超过 60 秒移入常驻验证 | README 3.3c |
| 推理强度 | 派活方按该线表现调整执行方推理强度 | 表头「推理强度」（README 3.2 第 3 条） |

## 7. 写法

适用于新写与修改的文档、任务书、交回与代码注释。**例外**：归档不追改；存量文档的写法与术语在下次修改时一并改。

1. 写成条款：一条一句，只写规则。
2. 规则须自解释；只有例外或歧义才加说明，且只说明例外本身。
3. 同一内容只写一处，其余引用。
4. 不写经过：日期、次数、线名、「曾经」不入文档。
5. 不写工具用法；工具细节写在工具自身，文档只写用途。
6. 不重述：已写明的规则不再附解释、举例或强调。
7. 自查：删去任一句后规则不丢失，则删去。
8. 按对象不同的规则写成表格：每行一类对象，末行「默认」管未登记与新增的；不写泛泛条款。
9. 术语以项目架构依据的术语一节为准。
10. 归档以外的文档始终有效：引用的路径、接口与事实一失效即改。
11. 代码层面的术语（语法、API、类型与工具名，如 try/catch、Proxy、capture）写原文，不译。
