# shiftboss

一个 AI 派活方带多个编程代理轮班干活的工作流工具，所有状态都建立在 git 上。

> **人只需要手工运行一次 `shiftboss init`。** 其余命令全部由派活方（AI）自己调用；人的工作是向派活方提需求、定优先级、验收结果。

- **派活方**（通常是一个 Claude 会话）写任务书、派活、核对交回、合并。
- **执行方**（Codex 等编程代理）各在自己的工作副本和分支上干活，干完推送。
- 推送会**响门铃**，叫醒派活方来核对；合并后由**常驻验证**在独立副本里生成并跑测试，出了问题再响门铃。

设计细节见 [DESIGN.md](DESIGN.md)。派活方与执行方的核心工作流规则见 [src/shiftboss/docs/README.md](src/shiftboss/docs/README.md)（由 [Rules.lean](tools/formal/Rules.lean) 单源导出）；工具入口、命令参数、通用开发约束与写法独立维护在 [src/shiftboss/docs/OPERATIONS.md](src/shiftboss/docs/OPERATIONS.md)。

规则维护、Markdown 导出与可选的 Lean 证明检查见 [规则维护说明](docs/formal/README.md)。日常工作流使用 Python 工具，安装和运行均无需 Lean。

## 为什么需要它

单个 AI 写代码已经够用；难的是让一个 AI 可靠地带多个 AI 长时间干活，同时不需要人一直盯着。规模和时长上去之后会出现几类问题，shiftboss 逐一对应：

1. **状态不靠记忆，靠 git 现算。** AI 的上下文会被压缩、会话会中断，脑子里记的进度不可靠。在办状态全部从任务书、分支和提交现算，派活方断线重连后照样知道每条线在哪。
2. **任务书写死「要什么」和「怎么算做到」。** 执行方常见的问题是做偏、自称完成、悄悄放宽标准。判据要求真实证据，派活方只做基本、快速的核对；耗时复现与细查写成脚本交后台运行，或单开核对线，不堵住合并与派发。不合格就打回，返工有次数上限。
3. **门铃驱动，人不用轮询。** 执行方推送或验证出结果时门铃叫醒派活方；需要人拍板的事用 `shiftboss ask` 登记到简报「待你定」，命令立即返回，派活方继续其余工作，不另开交互式问答等待回复。
4. **合并快、验证慢，两者分开。** 合并只做快速检查，随即推送；生成与全量测试交给独立副本里的常驻验证，出现回归时按批报告、附候选提交并开出票据，主线不因等测试而停顿。
5. **差错变成规则。** 错题本记下每次差错的出错方、原因与防范；反复出现的差错写成合并检查或钩子，让同类问题无法再发生。
6. **执行方软隔离。** 执行方只接触本地中转仓库，碰不到公开远端，不会误推或越权。

代价：

- 流程偏重，小改动也要走任务书；会话里的措辞调整、答疑等打磨由派活方直接做，不派。
- 质量上限取决于派活方写判据与核对的水平；工具只能拦住它能检查到的部分。
- 依赖 git 与本地多个工作副本，由 `shiftboss init` 一次搭好。

## 环境要求

- Python 3.11 以上。
- 派活方与执行方用的 AI 代理（Claude Code、Codex 等）需要自行安装并登录；shiftboss 不负责安装它们。
- 对 IDE 和编辑器没有要求：只要能在项目目录里和 AI 对话（终端、IDE 插件、桌面应用都行），就能使用。

## 让你的 AI 帮你装

在用 AI 编程助手（Claude Code、Cursor、Codex、GitHub Copilot 等）？把下面这段粘贴给它：

```text
Set up shiftboss on this PC for me: https://github.com/w359405949/shiftboss - follow docs/AI_SETUP.md in that repository.
```

它会先问你要在哪个项目启用、用哪个 AI 当派活方和执行方，再按 [docs/AI_SETUP.md](docs/AI_SETUP.md) 装好并核对。

## 安装

在本仓库里以可编辑模式安装：

```bash
pip install -e .
```

## 在项目里启用

这是唯一需要人手工执行的命令。在项目仓库根目录运行：

```bash
shiftboss init
```

它会做这些事：

- 把通用流程规则装进项目的 `shiftboss/` 目录（只读副本）；
- 在项目旁边建家目录 `<项目>.shiftboss/`，里面有本地中转仓库 `hub.git`、只给派活方看的 `control/`、执行方的工作副本，以及验证工作区；
- 读取项目根目录的 `shiftboss.toml`，各项配置的含义见 DESIGN.md 第 6 节；
不改项目的入口文档（`CLAUDE.md`、`AGENTS.md`）：执行方每轮的派活提示词指向 `shiftboss/README.md` 第 2、4 节；派活方的会话说明由你自行指向第 2、3 节。不跑 shiftboss 的会话不读流程文档。

`shiftboss` 的命令都要在项目工作树里运行，项目根目录按当前目录所在的工作树来认。

## 日常使用

以下命令都由派活方（AI）自己调用，人不需要手工执行；人只需要向派活方提需求、定优先级、验收结果。列出来是为了让人看懂派活方在做什么。

一件事从开始到收尾：

```bash
shiftboss taskbook new <名字> --kind task --copy codex1   # 建任务书
#   编辑 shiftboss/plans/<名字>/contract.md，写清要做什么、怎么算做到
shiftboss taskbook set <名字> --field 调度状态=待派        # 写完标成可派
shiftboss dispatch <名字> -m "按合同完成 2.1。"           # 派给执行方
shiftboss bell --once                                     # 等门铃：有人推送或验证出结果时返回
shiftboss inbox list                                      # 看哪些可以核对
shiftboss merge origin/codex/<名字>                       # 核对通过后合并
shiftboss merge --done <名字>                             # 收线归档
```

Codex TUI 甲方用 `shiftboss bell --detach --ignore-green --heartbeat-minutes 0` 挂起持续监听后继续其他工作；推送事件经 `codex queue` 定向投递到甲方会话，收到后运行 `shiftboss inbox list`。监听器在投递失败时保留游标重试，运行与投递记录在控制目录的 `bell-listener.log`、`bell-notify.json`。

Codex 乙方共用控制目录下的 `codex-home/` 作为 `CODEX_HOME`，开启共享记忆；首次初始化只取用户的登录与模型配置，不复制甲方会话、记忆、指令或钩子。后续模型配置以该目录的 `config.toml` 为准。仍采用软隔离。

其他常用命令：

| 命令 | 用途 |
| --- | --- |
| `shiftboss inbox status` | 当前所有在办线、执行方会话与验证进度一览 |
| `shiftboss dispatch <名字> --rework` | 打回后让执行方返工 |
| `shiftboss verify claim <票据> <任务书>` | 把验证报出的失败关联到修复线 |
| `shiftboss recover` | 执行方进程意外退出、常驻验证留下旧锁时把它们接回来 |
| `shiftboss regen` | 按项目的生成计划重新生成派生物并跑一遍闸（平时由常驻验证跑） |
| `shiftboss bootstrap --check` | 只读核验家目录、工作副本与项目里的流程规则副本，缺项就报告 |

各子命令的完整参数用 `shiftboss <子命令> --help` 查看。

### 简报完整显示

`shiftboss brief` 与回复结束钩子统一将最新完整简报原子写入控制目录 `BRIEF.md` 作为跨 CLI 兜底记录；支持展示钩子输出的 CLI 同时在终端完整显示当前问题，不支持直接展示的 CLI（如 Antigravity TUI）不强求终端输出。已归档修复的旧红保留在巡检原记录。包含修复的版本再报红时，该次回显进入当前问题。页面性能仅显示按中位耗时降序排列的最慢 3 页。阶段文档仍由派活方维护为简短、准确的重心说明；显示层不替它删减正文。

简报按会话与当前前置条件显示任务状态。「在跑」统计正在执行的会话。「待输入终端」显示仍打开并等待输入的执行方副本。「排队」里的「就绪」包含可首派和可续派的任务，「阻塞」列出前置条件、待议、会话中断等原因。可处理的交回进入「待核对」，已合入且可以结案的任务进入「待收尾」。

页面红按路由计数。「已认领」显示仍在办的责任任务书，执行与阻塞情况看对应任务在「在跑」或「排队」中的状态。

派活方待办也显示「就绪」和「阻塞」，按等待来源汇总并逐条列出缺少的结果。待办的等待条件只约束该项跟进，任务调度以任务书前置和会话状态为准。发布门铃只说明发布条件已经满足。仍待原页面、工具闸或 Web 导出回执时，用 `shiftboss todo wait T1 --on 页面巡检 --reason "等原商店配置页的正式回执"` 登记。新建待办时可在 `todo add` 直接传入同一组选项。收到实际结果后可直接按正文办理，或者用 `shiftboss todo ready T1` 解除阻塞。原触发条件和门铃通知记录继续有效。

### 阶段进度表

`control/PHASE.md` 的进度节以「进度表」结尾的二级标题开头，第一张表给出汇总。简报显示汇总和文档更新时间，分项与核对记录见阶段原文。

## 目录

采用 Python 打包指南推荐的 src 布局：包源码放在 `src/` 下，未安装时不会误导入仓库里的源码。

```text
src/shiftboss/      包源码：命令、执行方插件、平台脚本、钩子
src/shiftboss/docs/ 通用流程规则与任务书模板（装进项目的源）
tools/formal/       核心工作流规则单源、Markdown 导出与可选的 Lean 验证
tests/              测试
DESIGN.md           设计
```

### 任务交付前的快速检查

派活方用 `shiftboss taskbook set <任务名> --field '快速检查=["检查名"]'` 选取项目 `merge.fast_commands` 中的前台项，无额外项目脚本填 `[]`。未选择的任务拒派，未知名、重复项和后台项拒绝写入。

`shiftboss taskbook show <任务名> --checks` 显示登记的实际命令；`shiftboss check --list` 显示本次改动下会运行或跳过的项，不执行脚本。`shiftboss check` 按当前分支识别任务，合并按冻结提交识别任务；有多个归属时用 `--task <任务名>` 指定。共同结构守卫始终保留，项目项还须命中自己的 `when`；后台完整检查沿原登记运行。

前台登记项可用 `idle_timeout_seconds` 指定非负整数秒数；省略保留原无输出守卫，`0` 表示不设无输出超时，等待真实退出。普通 tsc 编译项设为 `0`，不设总时长限制；自写工具继续使用原守卫。 该编译项失败时返回完整诊断，不截取末尾行；真实非零退出码仍拒收。
