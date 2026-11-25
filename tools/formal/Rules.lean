import Lean

set_option warningAsError true

/-!
# ShiftBoss 工作流规则

下文的 @original 注释保留原工作流的自然语言条款。Markdown 阅读视图由此文件导出。
数学定义与对应原文相邻，组合转换和独立验证性质列在原文之后。

本模型以自然语言规范为对象，而非 Python 实现的验证。环境事件与投影假设
均在下文明确列出。PARTIAL 表示仅表达该条的一部分；未集成的定义不算已验证。
-/

namespace ShiftBoss

abbrev TaskId := Nat
abbrev SessionId := Nat
abbrev ItemId := Nat
abbrev DecisionId := Nat
abbrev CheckId := Nat
abbrev Revision := Nat

inductive Phase where
  | queued | running | returned | archived
  deriving DecidableEq, Repr

inductive Delivery where
  | progress | done | stopped
  deriving DecidableEq, Repr

inductive Publication where
  | pending | published | withdrawn
  deriving DecidableEq, Repr

inductive Resolution where
  | unfinished | complete | split | publicationOnly | rejected
  deriving DecidableEq, Repr

inductive WorkerState where
  | inactive | running | interrupted | cancelled
  deriving DecidableEq, Repr

inductive Answer where
  | pending | approved | declined
  deriving DecidableEq, Repr

inductive FailureKind where
  | page | tool
  deriving DecidableEq, Repr

/-- 采集序号按原始观测记录，不按通知送达顺序。 -/
structure FailureEvidence where
  kind : FailureKind
  source : Revision
  observedAt : Nat
  deriving DecidableEq, Repr

structure FailureQueue where
  clock : Nat := 0
  current : TaskId → Option FailureEvidence := fun _ => none
  retired : TaskId → Option (Nat × Revision) := fun _ => none
  history : TaskId → FailureEvidence → Prop := fun _ _ => False

structure Task where
  phase : Phase := .queued
  rounds : Nat := 0
  delivery : Delivery := .progress
  resolution : Resolution := .unfinished
  hasUnmerged : Bool := false
  sessionOpen : Bool := false
  process : WorkerState := .inactive
  sourceTask : Option TaskId := none
  followup : Bool := false
  producerConsumer : Bool := false
  producerMerged : Bool := false
  largeUi : Bool := false
  repair : Option Revision := none
  integrated : Bool := false
  awaitingAck : Bool := false
  deriving Repr, DecidableEq

def initialTask : Task := { phase := .queued }

/-- 授权允许多人或无人；互斥性是待证明的性质，而不是类型先验。 -/
structure State where
  task : TaskId → Task
  known : TaskId → Prop
  dispatcher : SessionId → Prop
  authority : SessionId → Prop
  dispatchDep : TaskId → TaskId → Prop
  mergeDep : TaskId → TaskId → Prop
  dispatchPublicationDep : TaskId → TaskId → Prop
  publicationDep : TaskId → TaskId → Prop
  followupPublicationDep : TaskId → TaskId → Prop := fun _ _ => False
  followupChecked : TaskId → Prop := fun _ => False
  publication : TaskId → Publication
  red : Bool
  blind : Bool
  executor : TaskId → SessionId → Prop := fun _ _ => False
  correctCopy : TaskId → SessionId → Prop := fun _ _ => False
  freeCopy : TaskId → Prop := fun _ => True
  checkList : TaskId → Option (List CheckId) := fun _ => some []
  foreground : CheckId → Prop := fun _ => False
  commonCheck : CheckId → Prop := fun _ => False
  checkMatches : TaskId → CheckId → Prop := fun _ _ => False
  checkPassed : TaskId → CheckId → Prop := fun _ _ => True
  modifiesChecks : TaskId → Prop := fun _ => False
  checkChangeAuthorized : TaskId → Prop := fun _ => False
  checksReviewed : TaskId → Prop := fun _ => False
  autoConfigured : TaskId → Prop := fun _ => False
  autoEligible : TaskId → Prop := fun _ => False
  outstanding : TaskId → ItemId → Prop := fun _ _ => False
  dependsOnAnswer : TaskId → ItemId → DecisionId → Prop := fun _ _ _ => False
  otherBlock : TaskId → ItemId → Prop := fun _ _ => False
  answer : DecisionId → Answer := fun _ => .pending
  includesRevision : Revision → Revision → Prop := fun source revision => source = revision
  failures : FailureQueue := {}

/-- 初始条件不预设依赖无环，也不预设存在派活方。 -/
def Initial (s : State) : Prop :=
  (∀ t, s.known t →
    (s.task t).phase = .queued ∧ (s.task t).rounds = 0 ∧
    (s.task t).hasUnmerged = false ∧ (s.task t).sessionOpen = false ∧
    (s.task t).resolution = .unfinished ∧ (s.task t).followup = false ∧
    (s.task t).producerMerged = false ∧ (s.task t).integrated = false ∧
    (s.task t).awaitingAck = false ∧ (s.task t).process = .inactive) ∧ (∀ a, ¬ s.authority a) ∧
    (∀ d, s.answer d = .pending)

/-- 只更新指定任务；其他状态维度不变。 -/
def updateTask (s : State) (t : TaskId) (v : Task) : State :=
  { s with task := fun k => if k = t then v else s.task k }

@[simp] theorem updateTask_same (s : State) (t : TaskId) (v : Task) :
    (updateTask s t v).task t = v := by simp [updateTask]

@[simp] theorem updateTask_other (s : State) (t k : TaskId) (v : Task)
    (h : k ≠ t) : (updateTask s t v).task k = s.task k := by
  simp [updateTask, h]

/-! # 原规则及形式化定义

标记 `@original` 划定导出的原文，`@clause` 标记条款的建模范围。
两者都是文档注释，数学语义由下方原生 Lean 声明表达。
-/

/-! @original intro

# 代理协作工作流

Git Feature Branch Workflow：派活方负责初步检验、合并与派发，后台设施按第 3.0 节启停。**红不阻断合并。**
本文档只写规则；项目专有内容见项目文档，工具细节见工具自身。
身份由用户或派发指定：派活方是用户指定承担派活的会话；执行方是 `shiftboss dispatch` 派出、在任务书「你的工作副本」里工作的会话。未被指定身份的读者两方都不是，不按第 3、4 节行事。

**派活方先守两条：** 需要用户决定或补充的事，登记到简报后继续推进主线，不调用交互式问答工具等回复；验收只做基本、快速的检查，耗时细查写成脚本交后台运行，或单开核对线，不占住合并与派发。下文的核对、复现、反证与确认均按这两条执行。

-/

/-! @status intro: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 0

## 0. 工具

本目录由 `shiftboss` 包安装进项目顶层 `shiftboss/`，不在此处修改（同目录的 `plans/` 是任务书，不属于装入的文件）；改动在包内 `docs/` 做，`shiftboss bootstrap` 同步，`--check` 报出不一致。
项目专有的约定（架构依据、术语、测试目录、证据目录、完成标准的不放松清单）见项目 `README.md` 指向的项目文档；文档写法见第 7 节。
只同步本目录文档用 `shiftboss bootstrap --docs-only`；核对用 `--docs-only --check`。此模式不准备副本、不改配额、远端或钩子，不能与 `--copies`、`--executor` 同用。
家目录：项目旁的 `<项目名>.shiftboss/`（`shiftboss.toml` 的 `copies_dir` 可改），放 bare 仓库 `hub.git`、全部执行方副本（`<执行方><序号>`）与验证工作区 `verify/`。
控制目录：家目录下的 `control/`（`shiftboss.toml` 的 `control_dir` 可改），放仅派活方读写的私有文档（执行方评估 `EXECUTORS.md`、错题本 `mistakes.md`）、台账、配额、门铃与验证报告；工作副本内不存放、不链接。**例外**：Codex 执行方共用其中 `codex-home/` 的配置、会话与记忆，与派活方的 `CODEX_HOME` 分开；执行方可只读其中 `verification/` 的日志与筛查，用于修认领给本线的红；`triage` 任务书的执行方另可只读 `patrol/` 的状态与日志。

| 入口 | 用途 |
| --- | --- |
| [`TEMPLATE.md`](TEMPLATE.md)、[`templates/`](templates/) | 任务书格式与各子类型骨架 |
| [`DONE.md`](DONE.md) | 完成标准：段内能做什么、怎么算做成 |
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

-/

/-! @status 0: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 1

## 1. 对应关系

| 标准流程 | 本工作流 |
| --- | --- |
| issue | 任务书 `shiftboss/plans/<动词>-<对象>/` |
| feature branch | `codex/<任务书名>` |
| checkout | 工作副本，一份任务书独占一个 |
| pull request | 交回 `delivery.md` |
| code review | 核对：派活方做基本快速检查，细查交后台或核对线 |
| CI | 常驻验证 |
| 关闭 issue | 归档至 `shiftboss/plans/archive/` |

-/

/-! @status 1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 1.1

### 1.1 任务书

| 文件 | 内容 | 写权 |
| --- | --- | --- |
| `meta.json` | 表头事实 | 只经工具修改 |
| `contract.md` | 合同，含「派发与交付」条款 | 派活方 |
| `rounds.md` | 各轮交代 | 派活方追加 |
| `delivery.md` | 交回 | 执行方，每轮重写 |

-/

/-! @clause 1.1
PARTIAL / INTEGRATED — 任务书写权与任务、会话身份相关。文件编辑表示写入种类；
具体文件格式和 CLI 校验留在工具中。
-/
inductive TaskbookWrite where
  | metadata | contractText | statusWord | appendRound | delivery
  deriving DecidableEq, Repr

def DispatcherOnDuty (s : State) (a : SessionId) : Prop :=
  s.dispatcher a ∧ s.authority a

def ExecutorOnTask (s : State) (a : SessionId) (t : TaskId) : Prop :=
  s.executor t a ∧ s.correctCopy t a ∧ (s.task t).sessionOpen = true ∧
    (s.task t).process = .running

def CanWriteTaskbook (s : State) (a : SessionId) (t : TaskId) : TaskbookWrite → Prop
  | .metadata => False
  | .contractText | .appendRound => DispatcherOnDuty s a
  | .statusWord | .delivery => ExecutorOnTask s a t

/-! @original 1.1.1

1. 子类型只决定合同骨架；子类型专有的派发与交付条件以任务书为准，生命周期见 2.4。
-/

/-! @status 1.1.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 1.1.2

2. 同一份任务书多轮时，在同一分支追加提交。
-/

/-! @status 1.1.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 1.1.3

3. 存量单文件任务书仍可使用，下次派活时迁移。
-/

/-! @status 1.1.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 1.1.4

4. `taskbook set` 的列表格（写入范围、派发前置、合入前置、快速检查）接受 JSON 字符串数组，或逗号、顿号、空白分隔的文本；路径含空格时用 JSON。坏 JSON、非字符串或空项在写入前拒绝。

-/

/-! @status 1.1.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2

## 2. 双方共守

-/

/-! @status 2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.0

### 2.0 节奏

-/

/-! @status 2.0: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.0.1

1. 敏捷：执行方只写代码并推送，派活方只核对与合并，验证一律在后台跑。
-/

/-! @status 2.0.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.0.2

2. 开发、提交、合并和常驻验证并行推进，提交与合并执行快速检查，合并后立即推送。
-/

/-! @clause 2.0.2
PARTIAL / INTEGRATED — 后台验证的速度不是合入前置。
-/
/-- 对给定合入许可谓词，后台普通报红不得改变其真值。 -/
def rule_2_0_2 (permission : State → Prop) : Prop :=
  ∀ s : State, permission { s with red := true } ↔ permission { s with red := false }

/-! @original 2.0.3

3. 常驻验证每轮快进到它当时能见到的最新提交，按批次验证，不逐提交爬。
-/

/-! @status 2.0.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.0.4

4. 合并冲突撤回并打回原线，由执行方合入 main 后重交；验证报红另开修复线，不打回原线、不阻断合并。
-/

/-! @clause 2.0.4
PARTIAL / INTEGRATED — 仅报红非阻断部分复用 2.0.2；冲突撤回、打回和修复线未建模。
-/

/-! @original 2.0.5

5. 验证与派生物生成滞后是正常状态，由常驻验证批量补齐；合并路径上不放任何耗时步骤（见 3.3 第 2 条）。
-/

/-! @status 2.0.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.0.6

6. 工具能完成的检查交给工具，不以人工逐项阅读、引用搜索或清单遍历重复代劳。已授权的旧依赖、生成目录清理和布局迁移直接执行，再由现成编译、构建或正式加载检查发现实际缺项；不把预先逐文件查引用作为清理前置。只沿工具真实报错定位、修正必要范围，复用已有结果，不为消除假设风险另加检查矩阵。

-/

/-! @status 2.0.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1

### 2.1 甲方（派活方）

-/

/-! @status 2.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.1

1. 职责是提需求、定优先级、验收，不是技术负责人。
-/

/-! @status 2.1.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.2

2. 任务书只写「要成立什么」「怎么算做到」，并列出现成件；未列出而被重复实现的，责任在甲方。
-/

/-! @status 2.1.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.3

3. 不写「怎么做」。**例外**：架构约束由甲方写死。
-/

/-! @status 2.1.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.4

4. 细节有分歧而无冲突时，以乙方为准；对错以检查结果为准。
-/

/-! @status 2.1.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.5

5. 验收只做基本、快速的检查：核对提交与范围、关键改动和已有检查证据，不把交回自述当作检查结果；不亲自重跑整套判据。耗时复现、逐项遍历、反证矩阵与细查写成脚本交后台运行，或单开核对线，不拖住合并与派发。
-/

/-! @status 2.1.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.6

6. 不写代码：项目代码的改动再小也写成任务书派出，派活方的时间留给合并与验收。**例外**：用户明确要求派活方自己改；shiftboss 自身见 3.1 第 2 条。
-/

/-! @clause 2.1.6
PARTIAL / INTEGRATED — 项目实现归乙方；用户明确要求时，派活方可直接改；
ShiftBoss 工具由派活方维护。审批、工作副本和身份分别表达。
-/
inductive CodeChange where
  | project | checks | shiftBoss
  deriving DecidableEq, Repr

def CanWriteCode (s : State) (a : SessionId) (t : TaskId) (userDirect : Prop) :
    CodeChange → Prop
  | .project => ExecutorOnTask s a t ∨ (DispatcherOnDuty s a ∧ userDirect)
  | .checks => (ExecutorOnTask s a t ∨ (DispatcherOnDuty s a ∧ userDirect)) ∧
      s.checkChangeAuthorized t
  | .shiftBoss => DispatcherOnDuty s a

/-! @original 2.1.7

7. 需要用户决定或批准的事只用 `shiftboss ask` 登记到简报「待你定」。这是立即返回的登记命令，不是交互式问答；不得另开 Ask／request_user_input、选择框或其他等待用户回复的流程。登记后立即推进其余工作，不反复催答；只有确实依赖该答案的事项待定，不暂停整条主线。需要用户补充的数据或证据（操作步骤、截图、文件、本机现场）用 `shiftboss need` 登记到「待你补充」，同样只搁置依赖它的事项。不得把超时、默认选项或未回复当作批准。
-/

/-! @clause 2.1.7
PARTIAL / INTEGRATED — 明确批准解除所依赖的用户裁定。裁定登记、所需证据
与其他阻塞的取得过程仍以环境事实表达。
-/
def ItemReady (s : State) (t : TaskId) (i : ItemId) : Prop :=
  s.outstanding t i ∧ ¬ s.otherBlock t i ∧
    (∀ d, s.dependsOnAnswer t i d → s.answer d = .approved)

/-! @original 2.1.8

8. 合同与交代只写这条线要做的事与判据，不写名额、并发、负载与其他线的调度状况；资源由派活方与工具调度，执行方不必关注。

-/

/-! @status 2.1.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.1.9

9. 每份任务书派发前须明确表头「快速检查」：只列本任务需要的已登记前台检查名，无额外项目脚本填 `[]`；缺清单、未知项或把后台项列入前台均拒派。

-/

/-! @clause 2.1.9
PARTIAL / INTEGRATED — 缺清单或清单含非前台项拒派。登记、命令和路径匹配是独立输入。
-/
def ValidQuickList (s : State) (t : TaskId) : Prop :=
  ∃ checks, s.checkList t = some checks ∧ ∀ c ∈ checks, s.foreground c

/-! @original 2.2

### 2.2 乙方（执行方）

-/

/-! @status 2.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.1

1. 实现方式与结构由乙方决定；合同未写死的即归乙方。检查与测试只在 [DONE.md](DONE.md) 第 2 节允许的范围内由乙方决定。
-/

/-! @clause 2.2.1
PARTIAL / INTEGRATED — 任务实现属于乙方。具体实现取舍以及 DONE 的判定待建模。
-/

/-! @original 2.2.2

2. 拿不准的自己定，理由写入交回。仅以下情形把相关事项标待议：用户才能定的取舍；须偏离架构约束；证据无法取得；新旧功能冲突无法两全。其余事项继续做，只有剩余事项全被阻塞才停下交回。
   **例外**：判据所需的发布物因常驻验证未通过而缺失，不算证据无法取得；该判据记「待发布后补」，其余条目做完再交回。
-/

/-! @clause 2.2.2
PARTIAL / INTEGRATED — 只有剩余事项全阻塞才可停下。发布后补通过独立核对结论表达；
条目级缺发布物的分类仍未建模。
-/
def CanStop (s : State) (t : TaskId) : Prop := ∀ i, ¬ ItemReady s t i

/-! @original 2.2.3

3. 任务书前提与事实冲突时，以事实为准并写明冲突。
-/

/-! @status 2.2.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.4

4. 不得编造：查不到的标未确认；不得放宽或删改断言；不得伪造判据回显。
-/

/-! @status 2.2.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.5

5. 停下时同样提交并推送。
-/

/-! @status 2.2.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.6

6. 不在会话里提问或等待回复：派活方不看会话。要裁定的写进交回标待议并推送，其余按第 2 条继续；派活方需用户裁定时按 2.1 第 7 条登记。
-/

/-! @clause 2.2.6
PARTIAL / INTEGRATED — 执行方通过条目和交回记录待议；模型只给用户答复事件更新批准状态。
派活方向用户登记答复请求的入口尚未建模。
-/

/-! @original 2.2.7

7. 关联文档与项目的架构依据（见项目 `README.md`）冲突时以架构依据为准，不改该文档，在交回「文档冲突」一段写明文档路径与冲突处。
-/

/-! @status 2.2.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.8

8. 新增、修改功能与解决合并冲突都不得让已有功能回退。
-/

/-! @status 2.2.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.9

9. 不暂停、不终止本线以外的进程（常驻验证、其他执行方）；测量条件做不到时如实记录。
-/

/-! @status 2.2.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.2.10

10. 交回与提交说明可用中文或英文。机器读的标记照写：执行状态写 `执行状态：进展／完成／停下` 或 `Status: progress／done／stopped`；待议写「待议」或 `PENDING`；合同状态行只改状态词（`未做`→`完成`／`待议`）。

-/

/-! @status 2.2.10: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.3

### 2.3 冲突

-/

/-! @status 2.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.3.1

1. 交回分支能无冲突合入 main 是执行方的责任（4.1 第 8 步）；hub 拒收与 main 冲突的推送，执行状态为「停下」的除外。
-/

/-! @status 2.3.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.3.2

2. 派活方合并时遇到派生物以外的冲突，`shiftboss merge` 自动撤回；派活方不解决冲突，在 `rounds.md` 追加一轮交代打回原线重新合并，不记退回、不算返工。
-/

/-! @status 2.3.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.3.3

3. 执行方解决冲突时权威内容逐块解决，不得让任一方已有功能回退；派生物整包取 main 一边，由常驻验证重新生成。
-/

/-! @status 2.3.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.3.4

4. 执行方无法确定的冲突取舍交回标待议，在交回写明两边各自的意图。

-/

/-! @status 2.3.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.4

### 2.4 生命周期

-/

/-! @status 2.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.4.1

1. 目标须有可达的完成状态：合同各条判据全部成立即做完。
-/

/-! @clause 2.4.1
PARTIAL / INTEGRATED — 合同完成需要全部判据成立。
投影：Resolution.complete 是经核对成立的外部事实，不是交回自述。
-/
def rule_2_4_1 (x : Task) : Prop := x.resolution = .complete

/-! @original 2.4.2

2. 执行方每做完一段即提交推送，接着做下一段；全部条目完成或剩余条目均被具体阻塞时停下。推送一次不算结束。
-/

/-! @status 2.4.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.4.3

3. 每个推送的提交各自核对、各自合并；合并不关会话、不归档。
-/

/-! @clause 2.4.3
PARTIAL / INTEGRATED — 合入不是关闭会话或归档。
-/
def rule_2_4_3 (before after : Task) : Prop :=
  after.sessionOpen = before.sessionOpen ∧ after.phase = before.phase

/-! @original 2.4.4

4. 执行方每次推送都在 `delivery.md` 顶部写执行状态：`进展`（接着做）、`完成`（合同条目全部完成）或 `停下`（被具体阻塞、待裁定或建议拆分）；派活方据此决定表头的调度状态与续派、收摊或裁定，不看会话猜。
-/

/-! @status 2.4.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.4.5

5. 做偏（产出不再指向合同判据）或分裂（做的过程中发现某一条目实为合同未预见的几件独立的事）时，执行方停下，交回写拆分建议：每份新任务书的目标与判据。合同本就列出的多个条目彼此独立，不算分裂。
-/

/-! @status 2.4.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 2.4.6

6. 派活方把拆分落成新任务书，表头 `来源` 指回原任务书。
-/

/-! @clause 2.4.6
PARTIAL / INTEGRATED — 拆出的任务记录原任务身份，拆分归档前至少有一条来源明确的新线。
拆分是否完整覆盖剩余合同条目待建模。
-/
def SplitHasSuccessor (s : State) (t : TaskId) : Prop :=
  (s.task t).resolution = .split → ∃ k, k ≠ t ∧ s.known k ∧ (s.task k).sourceTask = some t

/-! @original 2.4.7

7. 派活方核对认定做完或已拆分后，把该线确立的规则写进对应文档，再 `shiftboss.merge --done` 关会话并归档。交回已全部合入、只剩判据「待发布后补」的，当即归档。这个标记不阻断自动合入，也不自动生成待办。确需发布物才能执行的独立核对由派活方登记，常驻页面巡检按 3.0 第 6 条处理。核对后决定不合的（如性能线没有可合的改动），分支保留、不合入即归档。
-/

/-! @clause 2.4.7
PARTIAL / INTEGRATED — 核对完成、拆分、拒绝合入均可收线；仅发布后补时先归档。
发布补核另显式登记，不因归档自动产生。省略文档落实、分支保留及新任务书的实际写入。
-/
def rule_2_4_7 (x : Task) : Prop :=
  x.phase = .returned ∧
  ((rule_2_4_1 x ∧ x.hasUnmerged = false) ∨ x.resolution = .split ∨
   (x.resolution = .publicationOnly ∧ x.hasUnmerged = false) ∨
   x.resolution = .rejected)

def PublicationFollowup (s : State) (t : TaskId) : Prop :=
  (s.task t).resolution = .publicationOnly ∧ ∃ p, s.followupPublicationDep t p

/-! @original 2.4.8

8. 一份任务书最多派 20 轮；到上限 `dispatch` 拒派，按第 6 条拆分。
-/

/-! @clause 2.4.8
PARTIAL / INTEGRATED — 每任务派发次数有上限；到上限应拆分。
这里仅集成拒绝继续派发，拆分流程由抽象核对结论表达，尚无完整创建子任务语义。
-/
def rule_2_4_8 (x : Task) : Prop := x.rounds < 20

/-! @original 2.4.9

9. 调度状态（派活方写在表头）与执行状态（执行方写在交回顶部）对称；会话与提交由收件箱现算。

-/

/-! @status 2.4.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3

## 3. 派活方

-/

/-! @status 3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0

### 3.0 基础设施

-/

/-! @status 3.0: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0.0

0. shiftboss（包与本目录）由派活方维护，每次改动向用户汇报；协议落实到工具与对应权威文档。旧协议尚缺工具入口时，明确缺口并建立最小实现任务；必要的一次性人工处置须写明边界与后继，不得作为逐轮重复兜底。
-/

/-! @status 3.0.0: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0.1

1. 派活方只做初步检验、合并与派发，不跑生成、全量测试或打包。派活方会话间的并发由 UserPromptSubmit 钩子仲裁：用户最后对话的派活方会话持有派活权，其余会话的门铃、派活、合并被拒，被拒即退出派活流程。
-/

/-! @clause 3.0.1
PARTIAL / INTEGRATED — 最新用户指定的派活方会话持有权限，其他会话不得派活或合入。
-/
def rule_3_0_1 (s : State) (a : SessionId) : Prop :=
  DispatcherOnDuty s a

def transferAuthority (s : State) (a : SessionId) : State :=
  { s with authority := fun b => b = a }

/-! @original 3.0.2

2. 门铃保持在听：Codex TUI 以 `shiftboss bell --detach --ignore-green --heartbeat-minutes 50` 后台持续监听，响铃时经甲方自身的 `CODEX_HOME` 定向投递到甲方会话，收到后查收件箱，不轮询执行方进度；宿主支持流式监听（如 Claude Code 的 Monitor）时，以 `shiftboss bell --ignore-green --heartbeat-minutes 50` 持续接收、每行一条事件，监听到期即重挂；其余宿主以 `shiftboss bell --ignore-green --heartbeat-minutes 50` 单独作一条持续后台命令（时限 6 小时）。心跳固定每 50 分钟一次，不因分支推送、自动合入或其他通知顺延；每次响铃后监听器继续运行，不需要重挂；进程意外退出才恢复监听；只需事件通知时心跳设为 0。
   **退出判据**：本轮可处理事项全部办妥，其余事项仅等待执行方交回、发布或用户答复时，立即结束当前回复，让门铃推送唤醒下一轮。后台任务由任务书与收件箱继续追踪，结束当前回复不把任务标为完成。不得为等待新交回调用 sleep、反复读取门铃日志、轮询收件箱或发送重复进度；持续推进任务的要求不要求派活方占住当前轮次。等待执行方交回的验收由已有任务书与收件箱追踪，不另登记「立即可做」的重复待办。
-/

/-! @status 3.0.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0.3

3. 心跳的两项核心任务必须同时完成：一是运行 `shiftboss inbox list` 查漏，读取全部输出（含「⚠」行）并处理遗漏交回；二是运行 `shiftboss recover --check`，核对乙方会话是在正常执行，还是进程退出或因结构化错误中断。即使收件箱没有新交回，也不能省略会话检查。其他门铃核对收件箱与简报，并按 3.7 处理本轮可办事项；其他巡检均次于上述两项。发现明确意外中断时，先确认本轮自动恢复是否已经处理，避免重复投递；尚未处理的用 `recover` 正常接回，保留原会话与未提交文件，并确认恢复结果。终端存活不等于任务在推进；长时间未推送本身不作为中断判据，不据此打断正常长任务、重派正常完成待核对的线或恢复用户取消的轮次。
   **在跑为零时检查是否漏派**：每次心跳同时查看简报的实际在跑数与当前阶段目标；在跑为 0 而目标未完成时，必须判断是任务已收齐待合入、存在明确阻塞/用户暂停，还是遗漏了续派或新任务。可办交回当轮接合，可独立推进的任务正常派出，不得仅以“无新交回、无意外中断”收尾。确实只能等待时简述具体原因；方向或取舍无法判断时主动登记询问用户。未关闭会话不当作在跑，也不为凑数拆细任务、开满额度或恢复暂停事项。
-/

/-! @clause 3.0.3
PARTIAL / INTEGRATED — 恢复只接续实际意外中断，运行或用户取消的会话不能恢复。
心跳收件箱、是否漏派、恢复投递确认和并发锁仍由工具处理。
-/
def CanRecover (s : State) (a : SessionId) (t : TaskId) : Prop :=
  DispatcherOnDuty s a ∧ s.known t ∧ (s.task t).phase = .running ∧
    (s.task t).sessionOpen = true ∧ (s.task t).process = .interrupted

/-! @original 3.0.4

4. 门铃挂不上时告知用户，照常用 `inbox status` 核对。
-/

/-! @status 3.0.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0.5

5. 每次回复结束时 Stop 钩子显示 `shiftboss brief`（在办任务、派活方待办、错题、常驻验证三条支线、棘轮余量、性能、门铃、机器），供用户对照后台实际；派活方不必转述。派活方的在途事项一律经 `shiftboss todo` 登记（可带触发条件，满足时门铃响），简报即完整现场，不另写交接文件；要用户批准或决定的事经 `shiftboss ask` 进简报「待你定」。简报首行「该你处理」列出派活方现在就能动手的事项，收尾前逐项处理或说明暂不处理的理由；不空时 Stop 钩子拦下收尾一次。暂不处理的无主工具闸红，登记带条件的待办并在正文写明票据号，即不再计入。
   **及时回收待办**：`after` 只是避免反复查询的提醒时间，不是禁止提前处理的闸。处理相关门铃或快读同批原件时，若实际来源和结果已满足条件，当轮核对并关闭；被后续任务接续的旧条目合并说明后关闭。每项未完成待办写清实际缺口或触发事件，不把已完成的修复与尚缺的发布／复扫混作一批工作未做，不为等满固定分钟数保留已可办结的条目。
   同一批剩余事项可用一条待办关联多线：`shiftboss todo add "准确剩余与新输入触发条件" --when after:8h --line 任务甲,任务乙`。每条线仍保留自己的具体交回和未完成目标；合并提醒不等于关闭目标，也不靠正文提到任务名猜关联。待办的触发和等待条件只约束该项跟进。任务的派发和合入前置由任务书登记。
-/

/-! @status 3.0.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0.6

6. 常驻验证由派活方启停与重启，不等用户授权；没在跑时当场拉起。它分三条并行支线，`shiftboss verify start`／`stop` 一并启停：工具闸支线按提交生成、发布、跑测试与闸；页面支线（`shiftboss patrol`）发布前进时先核本批改到的页面，再逐页扫全部页面；定时支线各自调度构建冒烟等定时重活与自动合入，重检查执行期间继续自动合入。三条互不让路，检查不设总时长，连续无输出才判卡死。页面红记进门铃但不叫醒，派活方每次醒来看【常驻验证】成批处理；页面失败按当轮实证分诊并认领（`patrol claim`），开修复线或并入已有责任线。页面及工具闸的修复按第 2.4 节交付和收尾。修复合入并归档时，旧红立即退出简报的处理列表，无须等发布、复扫或完整工具闸，也不另挂等待这些结果的待办。原始失败与日志保留供查阅。归档后，包含修复的版本实际再报红时，以当次证据作为新问题分诊。沿用旧报告、旧版本再报和只读分诊归档都不构成一次新修复验收。发布落后时合入照常，页面支线自动暂停到发布追上（见 `shiftboss.patrol`）；依赖发布物的测试线同样等发布，派发前置写 `publish:<提交>`。红页多时可派 `triage` 任务书由执行方分诊，派活方核实其报告后开线；分诊不代替派活方每次醒来按归属核对当前遍的新红。
-/

/-! @clause 3.0.6
PARTIAL / INTEGRATED — 依赖已发布产物的测试任务在发布之前不能派出；
已合且归档的失败修复退出处理队列，保留历史。重报必须是新观测且来源含修复。
TaskId 在失败队列中是修复关联键，FailureEvidence 区分每次观察；外部提供来源祖先关系。
三支线启停和实际分诊分工暂未完整建模。发布撤回是明确的环境扩展。
-/
def rule_3_0_6 (s : State) (t : TaskId) : Prop :=
  ∀ p, s.dispatchPublicationDep t p → s.publication p = .published

def retireFailure (q : FailureQueue) (t : TaskId) (revision : Revision)
    (archivedAt : Nat) : FailureQueue :=
  { q with
    clock := max q.clock archivedAt
    current := fun k => if k = t then none else q.current k
    retired := fun k => if k = t then some (archivedAt, revision) else q.retired k }

def NewFailure (q : FailureQueue) (includes : Revision → Revision → Prop)
    (t : TaskId) (evidence : FailureEvidence) : Prop :=
  match q.retired t with
  | none => True
  | some (atArchive, repair) => atArchive < evidence.observedAt ∧ includes evidence.source repair

noncomputable def observeFailure (q : FailureQueue) (includes : Revision → Revision → Prop)
    (t : TaskId) (evidence : FailureEvidence) : FailureQueue := by
  classical
  exact { q with
    clock := max q.clock evidence.observedAt
    current := fun k => if k = t ∧ NewFailure q includes t evidence
      then some evidence else q.current k
    history := fun k old => q.history k old ∨ (k = t ∧ old = evidence) }

/-! @original 3.0.7

7. 项目根缺 `shiftboss.toml` 时由派活方生成：配置项见 `shiftboss.config`，取值从项目 README 提取，提取不到的问用户。
-/

/-! @status 3.0.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.0.8

8. 自动触发与后台运行的行为一律登记在 `shiftboss.config.AUTOMATION`，触发前读项目 `shiftboss.toml` 的 `[automation]` 开关，关即不做；开关状态在状态摘要里逐项标在名称后（如【常驻验证：开】），派活方据此判断哪些事会自动发生，不凭记忆。

-/

/-! @status 3.0.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1

### 3.1 流程

-/

/-! @status 3.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.1

1. 开工与换会话接手先跑 `shiftboss inbox status` 与 `shiftboss recover --check`。
-/

/-! @status 3.1.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.2

2. 写任务书，提交并推送。**例外**：shiftboss 自身由派活方直接修改。
-/

/-! @status 3.1.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.3

3. 派活方自己运行 `shiftboss dispatch`；目标副本须空闲。执行方命令行由插件解析，判断「没装」前先查插件。
-/

/-! @clause 3.1.3
PARTIAL / INTEGRATED — 正常派发须由当前派活方发起且有可用副本。插件解析留在工具中。
-/

/-! @original 3.1.4

4. 各线状态只以收件箱为准，不看进程与会话记录。
-/

/-! @status 3.1.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.5

5. 做成与否按 [DONE.md](DONE.md) 第 3 节任务书那一列判；派活方只做基本、快速的检查，通常几分钟内结束。先看已有脚本结果、关键日志与提交是否对应；只在能立即完成时补一个定向检查，不因判据多而逐项重跑。需要长时间启动页面、等待生成、完整复现或全面细查的，转脚本、常驻验证或独立核对线并继续主线；已有明确失败或缺失必要证据的如实退回，不以转后台冒充通过。
-/

/-! @status 3.1.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.6

6. 交代经 `dispatch` 写入轮次记录，只写本轮独有信息与实测数字，不带入核对中读到的实现细节；含反引号、反斜杠、`<>`、`$` 的经 `-F` 传入。
-/

/-! @status 3.1.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.7

7. 交代列出本轮能做的全部事项；要派活方裁定的写明，并让执行方跳过该项继续。
-/

/-! @status 3.1.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.8

8. 任务书引用的数字当场重算，复算命令一并写入，并注明对不上以执行方查到的为准。
-/

/-! @status 3.1.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.9

9. 执行方在做本轮时不追加交代：追加的写进合同或下一轮交代，交回停下后派出。严重影响本轮的，先 `--close`，再重开会话或 `--fresh`。`--recover` 只用于意外中断（断电、崩溃、执行方报错中断等）；挂住超时且试派被拒的线按意外中断处理，用 `--recover` 投「继续」接回。`--close` 前先看副本工作树，有未提交改动的不关；**例外**：副本一小时以上无文件变动的按卡死处理，`--close` 后不加 `--fresh` 续派，交代先收拾工作树里的改动再继续。派活报执行方起不来的，先看它打印的退出前输出：任务书、副本或启动参数的问题要修；查明是执行方自身的问题（如联网超时）的，不深究，按挂住超时同样的节奏稍后重派。同一件事反复失败或拿不准原因的，登记 `shiftboss puzzle`（简报「我的困惑」），写明试过什么、`--line` 列受影响的线；涉及命令失败的附上能复现现场的原样命令与报错首行，每条只写到用户能复现为止；门铃每次响时当即试一次，查明后 `--resolve` 写原因与处理。
-/

/-! @clause 3.1.9
PARTIAL / INTEGRATED — 意外中断与续派用不同动作表示。未提交文件、工作副本时限、
并发恢复去重和疑难登记的细节待建模。
-/

/-! @original 3.1.10

10. 合并后即推送；关会话与归档按 2.4。本地有合并提交时同步远端用 `git pull --no-rebase`。
-/

/-! @status 3.1.10: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.1.11

11. 归档的任务书不移回在办：后续另开任务书，表头 `来源` 指向归档的那份。
-/

/-! @clause 3.1.11
PARTIAL / INTEGRATED — 归档任务不重新成为在办任务。后续使用新标识，记录原任务。
-/
def rule_3_1_11 (x : Task) : Prop := x.phase ≠ .archived

def CanCreateTask (s : State) (a : SessionId) (t : TaskId) (parent : Option TaskId) : Prop :=
  DispatcherOnDuty s a ∧ ¬ s.known t ∧
    ∀ p, parent = some p → s.known p ∧
      ((s.task p).phase = .archived ∨ (s.task p).resolution = .split)

/-! @original 3.1.12

12. 命令链只用 `&&`；靠退出码判断成败的命令不接管道。

-/

/-! @status 3.1.12: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2

### 3.2 派活方另须决定

-/

/-! @status 3.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.1

1. 执行方按控制目录 `EXECUTORS.md` 第 1 节选；配额是可用副本上限，不是必须开满的目标，不因有空位而加任务、拆细或增加副本。
-/

/-! @status 3.2.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.2

2. 核对参考 `EXECUTORS.md` 第 2 节的已知风险，仍遵守 2.1 第 5 条的快速检查边界；其中耗时的复现转后台或独立核对线，不扩成派活方逐条重跑。该表何时更新由用户决定。
-/

/-! @status 3.2.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.3

3. 执行方的模型由用户指定，派活方只记录；推理强度由派活方按该线表现在任务书表头「推理强度」调整（low、medium、high、xhigh；不用 max、ultra，它们触发执行方自身的 plan 模式），不写即沿用执行方配置。
-/

/-! @status 3.2.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.4

4. 改已发布数据的形状时，范围包括消费端；旧断言只许收窄。
-/

/-! @status 3.2.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.5

5. 任务有自然独立的目标与验收、关键接口已稳定且协调成本低时才并行；共享底座正在变化、前后依赖紧或方向尚未明确时先串行推进。只做模块级粗分工，不为论证并行建立逐文件写权或依赖分析。
   长期写权规则：只区分业务代码与检查代码（含测试、检查辅助模块和基线）。所有执行方可改业务代码，不按实例、领域、目录或文件分配独占写权，不做逐文件占用、借权或审批；任务目标只用于减少重复。不同任务可同时修改同一文件，后提交方同步main解决实际冲突，文件重叠本身不阻塞派发。检查代码仅由main上任务书「改检查：是」授权，不再叠加路径清单授权；新增测试仍须按原规则审批。旧「写入范围」仅作任务目标提示，不参与权限判定；旧[guard] protected/owners不再形成业务目录或文件写权闸。此规则跨项目、阶段与会话有效。
-/

/-! @clause 3.2.5
PARTIAL / INTEGRATED — 写权由 CanWriteCode 表达，旧路径提示不构成权限条件。
协作成本与测试审批的完整语义待建模。
-/

/-! @original 3.2.6

6. 任务之间的先后写进任务书表头的派发前置与合入前置，不靠记忆；前置任务书归档才算满足，派活与合并入口未满足即拒绝。默认只设合入前置：接口与文字冲突在合入时对齐，缺的前置件由各线自补；只有前一线的产出是本线的输入数据时才设派发前置。
-/

/-! @clause 3.2.6
PARTIAL / INTEGRATED — 派发与合入前置任务须已归档；两类前置分别表示。
-/
def rule_3_2_6_dispatch (s : State) (t : TaskId) : Prop :=
  ∀ p, s.dispatchDep t p → (s.task p).phase = .archived

def rule_3_2_6_merge (s : State) (t : TaskId) : Prop :=
  ∀ p, s.mergeDep t p → (s.task p).phase = .archived

/-! @original 3.2.7

7. 派活时判定表头「破坏性」：会使既有能力不可用的写 `是` 并在合同列出允许失去的能力，其余写 `否`。
   派活只明确「改检查：是/否」，不列逐文件可写清单、不扫描合同路径作授权前置；必要实现与调用方可直接修改，合同目标不等于排他写区。交回证据仍放out/、不进提交。
-/

/-! @status 3.2.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.8

8. 合同的禁令只写用户或架构定过的事，不自造一刀切的禁令。
   明确改页面布局时可用「改布局」记录意图；布局基线属于检查代码，其写权统一由「改检查：是」授权，不另设路径或布局授权闸。

-/

/-! @status 3.2.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.9

9. 任务书按表头 `类别` 排优先次序；冲突或资源紧缺时次序在前的先做，派活方按此自行调度，不逐次报告用户：

   | 类别 | 次序 | 派发条件 | 资源紧缺或冲突时 | 结果的有效性 |
   | --- | --- | --- | --- | --- |
   | 架构 | 1 | 随时 | 先占副本与额度 | 有效 |
   | 开发 | 2 | 随时 | 让架构 | 有效 |
   | 修复 | 3 | 随时 | 按被挡住者的类别排；挡住常驻验证生成的按架构排 | 有效 |
   | 核对 | 4 | 随时 | 让前三类 | 清单以交回时的 main 为准 |
   | 性能 | 5 | 随时，同时只开一条 | 最先让出 | 每轮巡检从耗时最长的页面开始检查实际写法；只有确认不合理写法造成高耗时时才修，合理或证据不足则记录依据结束；不默认追加CPU剖析、独立计时、改前改后性能实验或页面矩阵，修改后的必要功能检查仍按影响范围做 |
   | 默认 | — | 未填按开发 | — | — |

-/

/-! @status 3.2.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.10

10. 并发按实际源码集成和阻塞解除的效果调整；目标清晰、持续产出的串行线保持连续，不因速度观感或空位打断、拆分。并行带来大量等待、冲突或辅助工作时收拢后续派发，不打断健康执行；开发线只跑规定快速检查，重度验证归常驻验证或核对线。
-/

/-! @status 3.2.10: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.2.11

11. 新接入的执行方先派一份 `onboard` 任务书；按 `taskbook new` 回显的参考答案逐题批改，批改结果报用户，作为更新 `EXECUTORS.md` 的依据。

-/

/-! @status 3.2.11: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3

### 3.3 合并

-/

/-! @status 3.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.1

1. 合并冲突按 2.3 撤回并打回原线。
-/

/-! @status 3.3.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.2

2. 合并即推送，不生成派生物、不跑测试或打包；打开页面等核对放在推送之后。
   任务书表头「改检查」声明本线是否改检查本身（快速检查运行的脚本、已登记测试、测试目录与普通测试基线），缺省为否：未声明的线改到检查本身在推送时拒收；声明为是的线，包括只改检查辅助模块的线，不自动合入，派活方逐项核对是任务书要求、未放松既有断言后以 `--checks-reviewed` 合入。页面布局指纹同属检查代码，统一由「改检查」授权；「改布局」仅记录改动意图。
   同时改了生成器与读取方的线两段合入：先合交回写明的生成器提交，待常驻验证发布越过它再合分支 tip；派生物缺新产物时读取方会在启动即崩。
-/

/-! @clause 3.3.2
PARTIAL / INTEGRATED — 前台快检、检查改动的授权和人工核对、生产者与读取方发布前置。
这里 publicationDep 单独记录读取端所需产物；producerConsumer 标记需要分段的任务。
不改变产物的例外以及实际 Git 推送事务仍未建模。
-/
def rule_3_3_2 (s : State) (t : TaskId) : Prop :=
  (s.task t).producerConsumer = true →
    (s.task t).producerMerged = true ∧
    (∀ p, s.publicationDep t p → s.publication p = .published)

def CanMergeCheckChange (s : State) (t : TaskId) : Prop :=
  s.modifiesChecks t → s.checkChangeAuthorized t ∧ s.checksReviewed t

/-! @original 3.3.3

3. 交回报了文档冲突时，合并后按第 7 节重写所列文档，冲突处改从架构依据；不阻塞派活。
-/

/-! @status 3.3.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.4

4. 项目在 `shiftboss.toml` 的 `[automerge] subtypes` 登记的子类型，交回满足自动合入条件（见 `shiftboss.automerge`）时由常驻巡检合并并推送，保留在办任务书与执行方原件；派活方核对后以 `shiftboss automerge --ack` 关闭会话、归档清理并推送。归档或推送失败不登记复核；有问题按实际原因另行处理。
-/

/-! @clause 3.3.4 | 4. 项目在 `shiftboss.toml`
PARTIAL / INTEGRATED — 已登记子类型和自动资格作为独立配置与交回证据输入。
自动合入复用必要的合入条件，不需要代理会话授权，也不允许改检查。
成功后的待复核状态由派活方 ack 关闭。外部提交、归档与推送失败尚未展开。
-/
def AutoConfigured (s : State) (t : TaskId) : Prop :=
  s.autoConfigured t ∧ s.autoEligible t ∧ ¬ s.modifiesChecks t

/-! @original 3.3.4

4. 验收发现差错时（含派活方自己的），在控制目录 `mistakes.md` 追加一条，格式见该文件开头。条目写进规则文档或代码检查后即从错题本删去，删前的全文留存在控制目录 `mistakes-archive/`。
   清理时按机制归并，逐条记录所落实的文档或脚本及核对结果；已有规则覆盖的不再重复造检查。尚未落实的合并为有负责人、完成条件的具体条目。归档表示差错处理规则已落实，不表示历史业务、页面或发布后补核全部通过；旧任务的一次性样本和已被现行规则替代的人工重测要求一并归档，不继续累加。 清单用 `shiftboss mistakes <plan.json>` 核对，显式 `--apply` 才执行；工具要求原件摘要相符、序号逐条唯一覆盖、依据文件存在、未完成项有负责人和完成条件，先保存原文与清单，再整理当前本。
-/

/-! @status 3.3.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.5

5. 核对不过就打回，不替执行方补救：记退回、记差错，交代只写「哪里不成立 ＋ 判据」。先查计数口径有没有被绕开（搬文件、改写形式、改清单），再看数字。
-/

/-! @status 3.3.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.6

6. 新增测试项需用户同意时，按 2.1 第 7 条登记「待你定」，批准后再登记测试（DONE.md 第 2 节第 7 条），其余工作继续；测试与构建线的每项新增，派活方核对必要性：守哪条规则、现有检查为何覆盖不到、同时删去了什么；说不清的打回。反证由执行方脚本或独立核对线完成：临时改回原样应失败，再恢复；派活方快速核对对应回显。
-/

/-! @status 3.3.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.7

7. 交回引用的日志抽查关键结论、失败项与所对应的提交，不逐份通读或重跑；与交回结论不符即按第 5 条处理。
   依赖前一步核对的合并、派活、认领或归档，确认该命令退出 0 后才另行调用；不以 shell 换行串接代替失败门槛。预期来自独立规范或已审来源，不从当前 actual 反造；动态计数由完整机读原件计算，不硬编码摘要。 Git 祖先判断的 0/1 与对象缺失等其他退出码分开处理；缺对象先获取对应 ref，不能把命令失败当作「不是祖先」。涉及同一工作树或会话台账的派活、关闭、合并与归档由工具共用工作树锁串行，派发锁覆盖读取台账到最终保存；并行仅用于彼此独立的读取及执行方工作，不能并发覆盖整份台账。
-/

/-! @status 3.3.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.8

8. 进展合并按核对过的提交号合并，不按分支最新位置。
-/

/-! @status 3.3.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.9

9. 界面改动的页面核对由常驻验证的页面闸按本批改动承担；报红按 3.3b 开修复线。
-/

/-! @status 3.3.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.10

10. 核对规则落实情况先确认规则的计量口径；迁移类除数值不变外抽查来源与名字语义相符。
-/

/-! @status 3.3.10: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.11

11. 每清零一类违规，提议一道守住它的检查；经用户审查同意后才登记到合并快速检查或推送守卫，不自动加。新增的检查须能单独运行，不依赖其他检查的结果或执行顺序。
-/

/-! @status 3.3.11: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.12

12. 修回归以引入它的提交为单位排查全部改动处。
-/

/-! @status 3.3.12: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.13

13. 清单类交回按项目的领域目录分表；派活方只做少量快速抽查，不要求逐领域、逐维度亲自复现。全量审查的独立复核与无问题区域抽查交脚本或单独核对线；报出的问题先快速核对来源与证据，证据不足的交核对线定位，确认后开修复线。发现漏项则补开修复线，并把审查盲区写进下一轮合同。空闲审查的触发与接续按 3.7。
-/

/-! @status 3.3.13: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.14

14. 「破坏性」为 `否` 的线，快速抽查交回「受影响的既有能力」的证据；耗时复现交后台或独立核对线。对不上按第 5 条处理。
-/

/-! @status 3.3.14: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.15

15. 打回前在项目说明与核心代码里查证判据，不凭「写法像违规」下结论。
-/

/-! @status 3.3.15: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.16

16. 执行方「做完了没推」时先读其副本里的交回再续派，不只催推送。
-/

/-! @status 3.3.16: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.17

17. 修用户报错的线，核对以复现路径经过用户原始调用栈的帧为准。 核对样本先确认目标数据与正式入口对应；找不到目标绑定不等于产品失败，也不自动扩大成逆向或页面矩阵。基本判据已成而追加样本无实际失败时，明确未验边界后收尾，不能靠连续补样本延长主线。
-/

/-! @status 3.3.17: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3.18

18. 全站页面闸失明（大面积回归未修）期间，不合入大范围界面重构。
-/

/-! @clause 3.3.18 | 18. 全站页面闸失明
PARTIAL / INTEGRATED — 全站页面验证失明时不得合入大范围界面重构。
-/
def rule_3_3_18 (s : State) (t : TaskId) : Prop :=
  ¬ (s.blind = true ∧ (s.task t).largeUi = true)

/-! @original 3.3.19

19. 判「待发布后补」或发布滞后前，先看最近一轮生成是否在该提交上完成；未完成即按生成失败处理。

-/

/-! @status 3.3.19: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b

### 3.3b 常驻验证

-/

/-! @status 3.3b: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.1

1. 停用期间的报告只作历史结果。
-/

/-! @status 3.3b.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.2

2. 报红进入收件箱，不阻断合并。
-/

/-! @clause 3.3b.2
PARTIAL / INTEGRATED — 常驻验证红不阻断普通合入。
普通红 red 与全站失明 blind 是独立维度；不得把不阻断解读为无条件许可。
数学语义复用 rule_2_0_2；报告写入收件箱未建模。
-/

/-! @original 3.3b.3

3. 生成结果在 main 前进后三方合并到最新 main 再发布；两侧都改过的路径本轮不发，由下一轮重算。
-/

/-! @status 3.3b.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.4

4. 派生物是否已发布看报告的 `publication`，不看是否全绿。
-/

/-! @clause 3.3b.4
PARTIAL / INTEGRATED — 发布与普通验证红为独立状态维度。实际报告和生成源身份待建模。
-/

/-! @original 3.3b.5

5. 超时预算的红归测试与构建线，先查生成与测试是否膨胀；测试与构建线只在没有其他在办线时派活，有在办线时它的票先认领挂起。
   开发线不各自跑例行构建，例行的构建对照由测试与构建线统一做，以免重复；测试与构建线积压的独立事项按事项拆成单独的线并行，判据需要构建的各线自行构建。
-/

/-! @status 3.3b.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.6

6. 生成红挡住整轮验证时，派活方停下引入它的线的当前一段，令其先修再继续。
-/

/-! @status 3.3b.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.7

7. 改了 `verify.py` 须重起常驻验证：`shiftboss verify stop` 后 `shiftboss verify start --publish`。
-/

/-! @status 3.3b.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.8

8. 修了验证器自身而主线没有新提交时，用 `shiftboss verify rerun` 让它重验已验过的提交（先停、后起）。
-/

/-! @status 3.3b.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.9

9. 开修复线前读失败日志：多项失败逐项归类，各类分开开线；任务书列出全部失败项。
-/

/-! @status 3.3b.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3b.10

10. 验证按批进行，报红只报告、不二分：筛查报告附本批中改过日志所提路径的候选提交，没有命中时列出整批；派活方据报告开 `sweep` 线定位来源，线索明确的直接开修复线。

-/

/-! @status 3.3b.10: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3c

### 3.3c 检查的两类

以下后台开关同时控制原守卫的前台移出与常驻工具闸登记。

| 守卫 | 项目 `[merge]` 开关 | 独立后台入口 |
| --- | --- | --- |
| 具名导入 | `named_imports_background` | `python -B -m shiftboss.named_imports_check` |
| JS/TS 模块语法 | `source_syntax_background` | `python -B -m shiftboss.source_guards syntax` |
| 对象字面量重复键 | `duplicate_keys_background` | `python -B -m shiftboss.source_guards duplicate-keys` |
| 默认 | 未登记或 `false` | 保留原前台检查 |

后台各自检查 `js_module_prefixes` 内全部 Git 登记模块，保留原语法、运行／类型导出、对象重复键、唯一源、缺源、符号链接与原错误判定；进度只在实际检查完成后报告，不截断清单。JSON/Python 语法仍在前台；新源未执行时仍未验。

| 类 | 特征 | 在哪跑 |
| --- | --- | --- |
| 快速检查 | 秒级；规则简单；只读源码，不依赖派生物与浏览器；能单独运行 | 提交钩子和合入时执行；可用 `shiftboss check` 定位；报违规即拒收 |
| 全量核对 | 耗时；全量；依赖派生物、构建或浏览器；要求精确定位 | 常驻验证或低频的核对线（任务书子类型 `sweep`）；报红进收件箱，按 3.3b |

项目快检的命令只在 `[merge] fast_commands` 登记，任务书表头「快速检查」只引用所需名称；交付前与合并时仅执行清单中且命中本次改动 `when` 的前台项。共同结构守卫不由清单关闭，后台完整检查不受任务选择影响。派发、任务书显示与执行入口解析同一份清单，不另抄命令。

已获用户批准的固定配置批可在 main 任务输入 `user-approved-*.json` 登记 `runtimePrefixApproval`：schema 为 `shiftboss/approved-runtime-prefix/v1`，列出配置路径、完整文件 SHA256 和精确 prefixes，并保留已答复裁定与逐文件摘要。远端只在候选配置字节一致时受理该运行准备前缀，闸的原脚本与参数仍按原身份检查；分支自行声明、未答复或配置变化均不授权。

登记为 `background = true` 的完整检查由常驻验证按批执行。`idle_timeout_seconds = 0` 表示等待真实退出码；省略该字段使用各自执行入口的无输出守卫。

Git 的 `pre-commit` 检查暂存的 JSON、Python 及配置范围内 JS/TS 的语法与转译，并按任务清单和暂存路径执行已登记的秒级前台快检。正常提交由钩子执行项目快检，遇到失败或未装钩子时可用 `shiftboss check`。正常 `shiftboss merge` 检查合入后的结果，合并事务跳过提交钩子的重复调用。

-/

/-! @clause 3.3c
PARTIAL / INTEGRATED — 共同守卫及清单中命中改动的前台项进入快速检查门槛。
检查分类、匹配的路径和各项检查结果是独立输入。秒级判定、用户审批与移动分类仍待建模。
-/
def RequiredQuickCheck (s : State) (t : TaskId) (c : CheckId) : Prop :=
  s.commonCheck c ∨
    (s.foreground c ∧ s.checkMatches t c ∧ ∃ checks, s.checkList t = some checks ∧ c ∈ checks)

def QuickPassed (s : State) (t : TaskId) : Prop :=
  ∀ c, RequiredQuickCheck s t c → s.checkPassed t c

/-! @original 3.3c.1

1. 新增检查、或把检查从一类挪到另一类，须经用户审查同意（3.3 第 11 条）。**例外**：快速检查单项实测超过 60 秒的，派活方直接挪进常驻验证的闸（用户已同意），开发线不等它。
-/

/-! @status 3.3c.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.3c.2

2. 检查的 `when` 覆盖它实际扫描的全部目录；只改未覆盖目录的合并不触发它，违规会漏进 main。

-/

/-! @status 3.3c.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4

### 3.4 拆分

-/

/-! @status 3.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4.1

1. 每份任务书须能独立验收；拆分用于澄清目标、缩小无法推进的范围或分离自然独立成果，不把拆分等同于并行。有前后依赖的拆出任务可以串行接续。
-/

/-! @status 3.4.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4.2

2. 表头「预计要动哪儿」是提示，不是限制。
-/

/-! @status 3.4.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4.3

3. 旧任务书理清的代价高过重写时就归档，余下的写成新任务书；归档写清状态格的依据，不伪造交回。
-/

/-! @status 3.4.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4.4

4. 进度指标须写明是哪几个数，并指向结构性判据。
-/

/-! @status 3.4.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4.5

5. 修复常驻验证报出的红一律新开会话（`--fresh`）。
-/

/-! @status 3.4.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.4.6

6. 执行方始终推不动时，先判断方向、判据和关键阻塞，再按 2.4 重定目标或拆分；不默认用更多任务、会话或并发解决方向问题。

-/

/-! @status 3.4.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.5

### 3.5 待议

能定的写入该条要求；需用户决定的按 2.1 第 7 条登记，其余照常。判断前快速核对执行方给出的证据；耗时复现交脚本或独立核对线，不等它再处理其他事项。

-/

/-! @status 3.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6

### 3.6 推进

-/

/-! @status 3.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6.1

1. 任务书链自行推进；交付模式、线的定位与 shiftboss 的问题由派活方直接定、直接改，写明理由。
-/

/-! @status 3.6.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6.2

2. 需求是否成立、是否引入新的能力类别需用户决定时，按 2.1 第 7 条登记「待你定」，只搁置依赖该决定的事项，其余工作继续。
-/

/-! @status 3.6.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6.3

3. 把要求归给用户前，沿来源链查用户原话；查不到的写成「派活方定」，向用户提起时说明是推断。
-/

/-! @status 3.6.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6.4

4. 登记选择或设计确认前，对照用户最近定的原则；已有答案的直接执行，不重复请求确认。
-/

/-! @status 3.6.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6.5

5. 用户需求原话有歧义且确实影响取舍时，用一句话写清理解与待定点，登记「待你定」；可独立推进的部分照常派发，不开问答等待。
-/

/-! @status 3.6.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.6.6

6. 用户报错缺少必要操作步骤时，先查已有上下文与日志，仍缺的登记「待你补充」；修复范围按用户描述的现象类定，不按首个复现页定，其余可做部分继续。

-/

/-! @status 3.6.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.7

### 3.7 待办与空闲工作

-/

/-! @status 3.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.7.1

1. 门铃是唤醒通知，处理范围以当前收件箱、简报、用户已授权的持续事项及自动开关为准；部分执行方在跑不免除派活方处理其余可办事项。
-/

/-! @status 3.7.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.7.2

2. 触发后的动作按下表执行，无须用户再次催办或重复授权。

| 对象 | 触发后的处理 |
| --- | --- |
| 条件已满足的待办 | 当轮按正文推进；仅在办妥或剩余工作已转入明确任务书或带真实触发条件的待办后，关闭原待办。 |
| 空闲全项目审查 | `idle_audit` 开启，门铃确认连续两次空闲且 main 自上次审查已前进时，派活方当轮建审查任务书、核对合同、提交推送并派出；建线本身不算派出。 |
| 用户已授权的持续性能排查 | 查看本轮巡检耗时最长的页面，先对照旧结论检查当前源码；写法合理则说明依据并结束，确认不合理写法导致高耗时才安排修复，不因页面仍慢而连续开深入分析或测量线。 |
| 旧提醒或重复通知 | 核对当前台账与提交，已办妥且无新增内容的跳过；仍处理本轮其他可办事项。 |
| 默认 | 在已有授权与开关范围内按类别次序推进；需要新授权或用户取舍的登记为待定，其余照常办理。 |

-/

/-! @clause 3.7.2
PARTIAL / INTEGRATED — 发布物补核可独立登记。所需发布物齐备并取得核对结论后关闭。
其余待办对象、定时门铃及转派待建模。
-/
def FollowupInputsReady (s : State) (t : TaskId) : Prop :=
  ∀ p, s.followupPublicationDep t p → s.publication p = .published

/-! @original 3.7.3

3. 暂不推进须写明具体阻塞或所缺新证据，并登记能解除它的触发条件；不能只因事项属于空闲工作或本轮门铃未点名它而延后。
-/

/-! @status 3.7.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.7.4

4. 上述处理完成后按 3.0 的退出判据结束回复；接续要求不构成为等条件成立而轮询或占住当前轮次的理由。

-/

/-! @status 3.7.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 3.8

### 3.8 断电／崩溃

派活方会话恢复时，由已安装的生命周期钩子运行 `recover` 接回意外中断的原会话，派活方按 3.0 核对基础设施；安装、事件、防重复与用户取消规则见 [RECOVERY.md](RECOVERY.md)。恢复命令成功不等于任务验收通过。

-/

/-! @clause 3.8
PARTIAL / INTEGRATED — 原线中断后恢复保留任务身份、合同核对与轮次。
具体会话令牌、恢复的宿主协议及文件系统状态待建模。
-/

/-! @original 4

## 4. 执行方

-/

/-! @status 4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1

### 4.1 流程

-/

/-! @status 4.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.1

1. `git fetch origin`；任务书以 `origin/main` 上的为准。
-/

/-! @status 4.1.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.2

2. 从 `origin/main` 的 `shiftboss/plans/<名字>/meta.json` 取「你的工作副本」与「分支」。当前目录与「你的工作副本」不符才停下；不在该分支、工作树里没有任务书都不是停下的理由。
-/

/-! @clause 4.1.2
PARTIAL / INTEGRATED — 执行方任务操作要求匹配副本。分支切换规则尚未建模。
-/

/-! @original 4.1.3

3. 切到该分支（远端没有就从 `origin/main` 建），合入 `origin/main`；`dispatch` 回显已切好并合过的跳过。
-/

/-! @status 4.1.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.4

4. 读 `contract.md` 与 `rounds.md`；`rounds.md` 末条为本轮交代。
-/

/-! @status 4.1.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.5

5. 按 `meta.json` 的 `完成标准` 查 [DONE.md](DONE.md) 第 2 节同名列：只做「必须」「是」的动作。
-/

/-! @status 4.1.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.6

6. 按合同「要做的事」做到要求写明的形态为止，不多不少；想到的扩展写进交回作建议。推进、停下与拆分按 2.4。
   表头「破坏性」为 `否` 时不得减少任何既有能力，不减少就做不成的停下标待议；为 `是` 时只可失去合同「允许失去的能力」所列，逐条在交回报告。
-/

/-! @status 4.1.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.7

7. 测试与构建线新增常驻测试在同一段内登记到 `shiftboss.toml` `[regen] plan` 的对应 gate。
-/

/-! @status 4.1.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.8

8. 交回前再 `git fetch origin` 并合入 `origin/main`，解决冲突；合入触及本线判据的，在合入后的代码上重跑。
-/

/-! @status 4.1.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.9

9. 交回引用的每份回显须出自最终代码，并覆盖交回所述的全部项；生成回显的临时脚本与回显一并留在证据目录，供派活方复现。
-/

/-! @status 4.1.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.1.10

10. 写 `delivery.md`（顶部写执行状态），由提交钩子执行当前任务书的快速检查，通过后推送。未安装钩子时用 `shiftboss check`。与 main 冲突的推送会被 hub 拒收，「停下」除外。
   推送回显列出认领给本线的红时，下一段先修它们。
-/

/-! @clause 4.1.10
PARTIAL / INTEGRATED — 交回需执行方写权及前台检查通过。Git 冲突和拒收的例外尚未建模。
-/

/-! @original 4.1.11

11. 引用的任务书用 `shiftboss taskbook show <名字>` 读，在办与已归档都可找到。

-/

/-! @status 4.1.11: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.2

### 4.2 卡住

-/

/-! @status 4.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.2.1

1. 做不到的不绕过：交回写明卡点并标待议，其余条目照常完成。
-/

/-! @status 4.2.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.2.2

2. 卡点报告立即推送。
-/

/-! @status 4.2.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.2.3

3. 禁令与正确结果冲突时标待议。

-/

/-! @status 4.2.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.3

### 4.3 写权

-/

/-! @status 4.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.3.1

1. 只写 `delivery.md`；`contract.md` 中只可改各条状态行的状态词。
-/

/-! @clause 4.3.1
PARTIAL / INTEGRATED — 任务书执行方写权复用 CanWriteTaskbook。
-/

/-! @original 4.3.2

2. 发布数据是权威；页面与之不符时，默认页面有误。
-/

/-! @status 4.3.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.3.3

3. 必要的业务实现与调用方直接改，交回简述实际范围，不受旧「写入范围」路径清单限制；检查代码须先由派活方以「改检查：是」授权，不绕过。
-/

/-! @clause 4.3.3
PARTIAL / INTEGRATED — 业务和检查写权见 CanWriteCode；检查须任务书明确授权。
-/

/-! @original 4.3.4

4. 不改 shiftboss（包与本目录）；需要改时停下，在交回写明要改什么、为什么。
-/

/-! @clause 4.3.4
PARTIAL / INTEGRATED — ShiftBoss 工具写权见 CanWriteCode；请求维护的交回语义待建模。
-/

/-! @original 4.3.5

5. 不跑派生物生成、不提交派生物：派生物只由常驻验证生成与发布；在编辑器里构建 ROM 不受此限。
   同时改了生成器（项目 `[merge] producer_paths`）与读取派生物的代码时，生成器改动单独成一个提交并在交回写明其提交号；读取方须等发布物带上新产物后才能合入（`shiftboss merge` 据此拒绝）。生成器改动不改变产物的，交回附逐字节对照，派活方以 `--outputs-unchanged` 合入。
-/

/-! @clause 4.3.5
PARTIAL / INTEGRATED — 读取端发布约束复用 3.3.2；生成权限及不变产物例外待建模。
-/

/-! @original 4.3.6

6. 交回引用的回显、截图与转储放在 `out/<任务书名>/` 或 `out/<子目录>/<任务书名>/` 下，归档时整目录删除；干净检出与只为一次核对存在的大体积中间产物放系统临时目录，目录名含任务书名，用完即删。 归档清理包括派活方转存副本、执行副本与该任务的临时浏览器 profile、下载和静态包，不因转存到另一空间而永久保留。个别有长期价值的脚本、最小样本或结论，先按项目既有目录和写权经正常核对、提交与推送保存，再删除临时副本；仍被在办任务实际使用的最小输入移交给该任务，随其归档清理。项目、用户持久数据与共用验证现场不按任务残留清理。
-/

/-! @status 4.3.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.3.7

7. 项目说明登记的共用验证现场（存档、即时存档等）按项目说明的缓存位置取用与生成，不放 `out/`，不随归档删除。
-/

/-! @status 4.3.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.3.8

8. 表头「关联在办线」列出的线，可只读查询其会话了解改动范围与进度；不据此改变本线范围，不依赖其未合入的改动，需协调的写进交回。
-/

/-! @status 4.3.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 4.3.9

9. 大 JSON 用 `shiftboss inspect <文件> --pointer /result/status` 先取明确字段；字典与数组分开显示类型和长度，不直接打印整段 reasons、state 或未知嵌套对象。它复用项目输出协议读取完整原件、校验引用，只限制显示，默认最多 4000 字节；省略的预览不能充当完整失败集合或通过证据。验证 run 用 `--case resource-contracts` 或 `--script engine/tools/structure-check.mjs` 按实际 command 取阶段；无匹配或不唯一时报错，不套用历史 gate 编号。查看成功不代表验证通过；需要门槛时加例如 `--pointer /returncode --expect-json 0`，不相等退出 1，读取或选择失败退出 2。事件按生产端协议和同调用身份配对，缺身份或终态保持未知，命令总退出前不冻结为最终通过。

-/

/-! @status 4.3.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5

## 5. 通用

-/

/-! @status 5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.1

1. 判据须能区分做成与没做成；新检查须反证：改回原样应失败。
-/

/-! @status 5.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2

2. 范围按需改动的文件倒推，含消费端。
-/

/-! @status 5.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.3

3. 继承的前提须重新核实。
-/

/-! @status 5.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.4

4. 复核走另一条独立路径。

-/

/-! @status 5.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.1

### 5.1 工具化与文档化（长期强制规则）

项目已有清理入口时，须在项目说明明确登记可执行命令与清理范围；空间不足、任务归档和临时产物回收优先调用该入口。按当前台账让对应输出停止写入后执行，不逐文件做引用资格检查。可丢弃的 out 不因仍有历史引用而永久保留；确属在办必需的最小输入按第4.3节移交。去重、压缩或整份转存不能替代临时产物回收，只有现成入口不覆盖的明确范围才补工具。

工具化与文档化主要约束甲方的需求分析、任务分派、交付核对和流程维护：将反复发生的机械工作交给工具，将稳定规则写入权威文档，减少每轮人工分析与操作。甲方负责这些流程载体，不将其转成乙方的例行脚本、取证、台账或长报告任务。

本节跨阶段有效；乙方以实现项目代码、执行规定检查和简短交回为主。项目功能本身需要的脚本或文档按任务要求交付，不因本节普遍增加开发前置工作。已有工具或权威文档必须直接使用；可重复的机械操作必须落实为可复用命令或脚本，稳定的机制、约定与处理流程必须写入对应权威文档并由任务引用。不得用人工逐项操作、反复搜索或会话解释代替这些载体；尚缺载体时补齐最小工具或文档，不把每轮重新分析当作完成。

| 对象 | 必须落实的位置 |
| --- | --- |
| 已确认的机制、边界与约束 | 写入对应权威文档，任务书引用该处，不以会话解释代替规则。 |
| 可机器判定的重复核对 | 必须复用现有脚本或检查，只处理其实际输出的失败或未覆盖项；缺长期守卫时按 3.3c 与 DONE 第 2 节申请、实现和登记，不改由人工逐项阅读。 |
| 可重复的机械操作 | 使用或补齐可复用命令／脚本与明确输入输出，包括批量清理、依赖整理、调度和来源去重；不逐项手工执行，不每轮重写同一临时脚本。 |
| 一次性取证 | 临时脚本与回显按 4.3 保存和清理；需要长期复用的操作或规则转入工具和权威文档，不能留作持续人工流程。 |
| 不能自动判定的取舍或证据缺口 | 写明所需事实、人工裁定范围与停止条件；独立核对线也不得以人工逐项核对替代可用的机器判据。 |

-/

/-! @status 5.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.1.1

1. 任务书的每条判据须指向现成规则、执行入口和预期结果，尚缺的载体列入明确交付或后继任务。
-/

/-! @status 5.1.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.1.2

2. 派活方核对结构化结论与少量关键证据；同源同结果复用，只有相关输入、实现或有效证据变化时才重核。
-/

/-! @status 5.1.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.1.3

3. 文档说明、文件身份、检查接线与业务通过分别报告，不互相替代。


-/

/-! @status 5.1.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2

### 5.2 轻量协作与变动跟踪

本节优先于旧任务书、轮次、输入和工具流程中的冲突要求。

-/

/-! @status 5.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2.1

1. 分工只按任务目标减少重复实现，写权长期只区分业务与检查两类；不做实例/领域/目录/逐文件写权分析，不把归属、借权、返权或依赖图作为编码与派发前置。
-/

/-! @status 5.2.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2.2

2. 任务范围应覆盖完成目标所需的相关源码；执行方直接修改相关实现和调用方，后提交的一方合入最新 main 并解决冲突，不覆盖或丢弃他人改动；检查、测试与冻结项仍按已有明确授权处理。
-/

/-! @status 5.2.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2.3

3. 未经用户明确要求，禁止计算或校验任何 SHA，禁止以 SHA 作为派发、续派、审阅、合并或归档条件；不得自行设例外。
-/

/-! @status 5.2.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2.4

4. 文件变动、候选与提交关系直接使用 Git、git status 和 git diff 跟踪，不另建逐文件身份或摘要台账。
-/

/-! @status 5.2.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2.5

5. 任务书写目标和必要边界；交回简述实际代码改动、已有检查结果及确切未完项，不写大篇幅依赖、读写权或身份分析，不为报告新增脚本。
-/

/-! @status 5.2.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 5.2.6

6. 乙方以项目代码实现为主，按规定检查并简短交回；甲方将自身重复的需求分析、派活和核对流程工具化、规则文档化。辅助工作只做必要最少部分，不将甲方流程负担转给乙方，不反复复制或扩写。

简报“交付推进”按 main 的 Git 历史统计自最近源码合入后的连续仅报告交回；重复门铃、任务分派、文档同步与归档不增加计数，新的源码合入后清零。默认连续5次告警，进入简报「该你处理」与既有Stop收尾提醒；达到阈值或计数增长时提醒，未变化不反复拦截，不阻塞乙方编码或提交，不新增检查；派活方说明瓶颈并调整行动，无法判断或决断时用 ask。未提交代码不当已集成成果。

-/

/-! @status 5.2.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 6

## 6. 通用开发约束

各项目沿用；项目只在自身说明里补具体路径与口径。

| 约束 | 规则 | 落实 |
| --- | --- | --- |
| 不减能力、不留兼容 | 改动默认不减少既有能力；靠同一提交把调用方与数据改到新形，不写兼容层、适配层、迁移别名或双写；确需失去的能力逐条列出 | 表头「破坏性」（3.2 第 7 条） |
| 环境包安装 | 环境包缺失时提醒用户自行安装；未经用户明确要求，不得在项目或执行副本内安装环境包 | 派活、开发与环境准备 |
| 依赖显式 | 用到的依赖写在自身声明里、经明文接口取得；不靠全局预载、全量登记或调用方顺带准备；缺声明即报错，不静默回退 | 项目登记的显式依赖检查 |
| 修在共用处 | 同类缺陷修在共用部件上，不逐页补丁；改共用部件列出全部使用方 | 合同（TEMPLATE 第 3 节第 13 条） |
| 退化归因 | 修复交回写引入提交与归类：他处改动击穿本处（架构问题）或同一功能内改动失误（执行问题） | 合同（TEMPLATE 第 3 节第 19 条） |
| 检查不由被检者改 | 检查脚本、已登记测试与基线只许表头「改检查：是」的线改；基线只减不增 | 推送守卫、合并检查（DONE 第 2 节） |
| 布局固定 | 页面布局以几何指纹基线固定；基线写权统一用「改检查：是」，实际页面规则照常校验 | 检查写权守卫、页面闸 |
| 写权分类 | 业务代码开放；检查、测试和基线按main任务书「改检查」授权，不逐目录/文件授权 | 共用检查代码分类、推送与合并入口 |
| 生成输入 | 普通开发只交源码；由常驻验证按实际源批量生成并报告失败，不阻断源码合入 | `shiftboss verify`；专项取证许可见 DONE 第 2 节 |
| 页面验收 | 开发线只点名少量路由与交互样本，不跑页面矩阵；全量与影响面由常驻验证核对；未通过的在 main 同负载对照，与 main 相同的认可 | 合同（TEMPLATE 第 3 节第 20 条） |
| 说明的去处 | 机制解释、限制说明、实现取舍与未确认项写进交回；界面只放用户操作所需的名称、值与状态（不可写原因进选择器状态栏），代码注释按第 7 节写法 | 合同、派活方合入时核对 |
| 看图 | 布局判据先用页面闸的 JSON（几何、指纹、就绪状态）；截图只在判据需要视觉判断时查看，一轮内集中在末尾看 | 带图会话下一轮开新会话（`shiftboss dispatch`） |
| 共用主机 | 重度验证不放开发线；开发线浏览器核对并发 1；不设全机浏览器名额；耗时不设硬门槛，卡死按无进展判；页面核对、巡检与性能工作让开发线：页面核对前等 1 分钟负载低于 20（最多 60 分钟，仍不满足则与 main 同负载对照），巡检与定时项在高负载时暂停 | DONE 第 2 节、常驻验证（`patrol.HIGH_LOAD`） |
| 快速检查轻量 | 合入时的快速检查单项超过 60 秒移入常驻验证 | 3.3c |
| 推理强度 | 派活方按该线表现调整执行方推理强度 | 表头「推理强度」（3.2 第 3 条） |

-/

/-! @status 6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7

## 7. 写法

适用于新写与修改的文档、任务书、交回与代码注释。**例外**：归档不追改；存量文档的写法与术语在下次修改时一并改。

-/

/-! @status 7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.1

1. 写成条款：一条一句，只写规则。
-/

/-! @status 7.1: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.2

2. 规则须自解释；只有例外或歧义才加说明，且只说明例外本身。
-/

/-! @status 7.2: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.3

3. 同一内容只写一处，其余引用。
-/

/-! @status 7.3: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.4

4. 不写经过：日期、次数、线名、「曾经」不入文档。
-/

/-! @status 7.4: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.5

5. 不写工具用法；工具细节写在工具自身，文档只写用途。
-/

/-! @status 7.5: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.6

6. 不重述：已写明的规则不再附解释、举例或强调。
-/

/-! @status 7.6: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.7

7. 自查：删去任一句后规则不丢失，则删去。
-/

/-! @status 7.7: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.8

8. 按对象不同的规则写成表格：每行一类对象，末行「默认」管未登记与新增的；不写泛泛条款。
-/

/-! @status 7.8: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.9

9. 术语以项目架构依据的术语一节为准。
-/

/-! @status 7.9: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.10

10. 归档以外的文档始终有效：引用的路径、接口与事实一失效即改。
-/

/-! @status 7.10: UNFORMALIZED（未纳入本版数学语义） -/

/-! @original 7.11

11. 代码层面的术语（语法、API、类型与工具名，如 try/catch、Proxy、capture）写原文，不译。
-/

/-! @status 7.11: UNFORMALIZED（未纳入本版数学语义） -/

/-! # 组合语义

除下列显式转换外，不假定任何动作合法。环境输入不等价于 Agent 权限。
TaskId 是任意自然数，不限制系统任务数。任务可新增，依赖关系为固定输入。
删除任务、改依赖、真实 Git 事务及完整会话生命周期尚未建模。
sessionExit 表示派活会话退出；执行方意外中断与用户取消单独建模。
requeue 是对后续轮次的简化。
因此下文的死锁结论只针对相应投影，不能外推成生产系统已证死锁。
-/

def CanDispatch (s : State) (a : SessionId) (t : TaskId) : Prop :=
  s.known t ∧ rule_3_0_1 s a ∧ (s.task t).phase = .queued ∧
  rule_2_4_8 (s.task t) ∧ rule_3_2_6_dispatch s t ∧ rule_3_0_6 s t ∧
  s.freeCopy t ∧ ValidQuickList s t ∧ ∃ worker, s.executor t worker ∧ s.correctCopy t worker

def MergeBase (s : State) (t : TaskId) : Prop :=
  s.known t ∧ rule_3_1_11 (s.task t) ∧
  (s.task t).hasUnmerged = true ∧ rule_3_2_6_merge s t ∧
  rule_3_3_18 s t ∧ QuickPassed s t ∧ CanMergeCheckChange s t

def CanMerge (s : State) (a : SessionId) (t : TaskId) : Prop :=
  rule_3_0_1 s a ∧ MergeBase s t ∧ rule_3_3_2 s t

def CanAutoMerge (s : State) (t : TaskId) : Prop :=
  MergeBase s t ∧ rule_3_3_2 s t ∧ AutoConfigured s t

/-- 生成器先合；发布门槛只约束读取端，不约束生成器本身。 -/
def CanMergeProducer (s : State) (a : SessionId) (t : TaskId) : Prop :=
  rule_3_0_1 s a ∧ MergeBase s t ∧
  (s.task t).producerConsumer = true ∧ (s.task t).producerMerged = false

def CanArchive (s : State) (a : SessionId) (t : TaskId) : Prop :=
  s.known t ∧ rule_3_0_1 s a ∧ rule_2_4_7 (s.task t) ∧ SplitHasSuccessor s t

def CanDeliver (s : State) (a : SessionId) (t : TaskId) (d : Delivery) : Prop :=
  s.known t ∧ CanWriteTaskbook s a t .delivery ∧ (s.task t).phase = .running ∧
  QuickPassed s t ∧ (d = .stopped → CanStop s t)

def merged (s : State) (t : TaskId) (automatic : Bool) : State :=
  updateTask s t { s.task t with
    hasUnmerged := false, integrated := true, awaitingAck := automatic }

def archived (s : State) (t : TaskId) (archivedAt : Nat) : State :=
  let closed := updateTask s t { s.task t with
    phase := .archived, sessionOpen := false, process := .inactive, awaitingAck := false }
  match (s.task t).repair, (s.task t).integrated with
  | some revision, true => { closed with failures := retireFailure s.failures t revision archivedAt }
  | _, _ => closed

@[simp] theorem archived_authority (s : State) (t : TaskId) (archivedAt : Nat) :
    (archived s t archivedAt).authority = s.authority := by
  simp only [archived]
  split <;> rfl

@[simp] theorem archived_task (s : State) (t : TaskId) (archivedAt : Nat) :
    (archived s t archivedAt).task t =
      { s.task t with phase := .archived, sessionOpen := false, process := .inactive, awaitingAck := false } := by
  simp only [archived]
  split <;> exact updateTask_same _ _ _

inductive Event where
  | userPrompt (a : SessionId)
  | createTask (a : SessionId) (t : TaskId) (parent : Option TaskId)
  | dispatch (a : SessionId) (t : TaskId)
  | deliver (worker : SessionId) (t : TaskId) (d : Delivery)
  | finishItem (worker : SessionId) (t : TaskId) (i : ItemId)
  | userReply (d : DecisionId) (approved : Bool)
  | review (a : SessionId) (t : TaskId) (r : Resolution)
  | merge (a : SessionId) (t : TaskId)
  | autoMerge (t : TaskId)
  | ackAutoMerge (a : SessionId) (t : TaskId) (archivedAt : Nat)
  | mergeProducer (a : SessionId) (t : TaskId)
  | requeue (a : SessionId) (t : TaskId)
  | sessionExit (a : SessionId)
  | workerInterrupted (t : TaskId)
  | workerCancelled (t : TaskId)
  | recover (a : SessionId) (t : TaskId)
  | archive (a : SessionId) (t : TaskId) (archivedAt : Nat)
  | publish (p : TaskId)
  | withdraw (p : TaskId)
  | verifyResult (red : Bool)
  | pageHealth (blind : Bool)
  | observe (t : TaskId) (evidence : FailureEvidence)
  | registerFollowup (a : SessionId) (t : TaskId)
  | closeFollowup (a : SessionId) (t : TaskId)
  deriving Repr

inductive Step : State → Event → State → Prop where
  | userPrompt (s : State) (a : SessionId) (h : s.dispatcher a) :
      Step s (.userPrompt a) (transferAuthority s a)
  | createTask (s : State) (a : SessionId) (t : TaskId) (parent : Option TaskId)
      (h : CanCreateTask s a t parent) :
      Step s (.createTask a t parent)
        { updateTask s t { initialTask with sourceTask := parent } with
          known := fun k => k = t ∨ s.known k }
  | dispatch (s : State) (a : SessionId) (t : TaskId) (h : CanDispatch s a t) :
      Step s (.dispatch a t) (updateTask s t
        { s.task t with
          phase := .running, sessionOpen := true, process := .running, rounds := (s.task t).rounds + 1 })
  | deliver (s : State) (a : SessionId) (t : TaskId) (d : Delivery)
      (h : CanDeliver s a t d) :
      Step s (.deliver a t d) (updateTask s t
        { s.task t with
          delivery := d
          hasUnmerged := true
          phase := if d = .progress then .running else .returned })
  | finishItem (s : State) (a : SessionId) (t : TaskId) (i : ItemId)
      (hk : s.known t) (ha : ExecutorOnTask s a t) (hr : (s.task t).phase = .running)
      (hi : ItemReady s t i) :
      Step s (.finishItem a t i)
        { s with outstanding := fun k j => s.outstanding k j ∧ (k ≠ t ∨ j ≠ i) }
  | userReply (s : State) (d : DecisionId) (approved : Bool) (h : s.answer d = .pending) :
      Step s (.userReply d approved)
        { s with answer := fun k => if k = d then
            (if approved then .approved else .declined) else s.answer k }
  -- 核对结论 r 是外部抽象输入，未验证证据真实性与完备性。
  | review (s : State) (a : SessionId) (t : TaskId) (r : Resolution)
      (hk : s.known t) (ha : rule_3_0_1 s a) (h : (s.task t).phase = .returned) :
      Step s (.review a t r) (updateTask s t { s.task t with resolution := r })
  | merge (s : State) (a : SessionId) (t : TaskId) (h : CanMerge s a t) :
      Step s (.merge a t) (merged s t (s.task t).awaitingAck)
  | autoMerge (s : State) (t : TaskId) (h : CanAutoMerge s t) :
      Step s (.autoMerge t) (merged s t true)
  | ackAutoMerge (s : State) (a : SessionId) (t : TaskId) (archivedAt : Nat)
      (h : CanArchive s a t) (ha : (s.task t).awaitingAck = true)
      (time : s.failures.clock ≤ archivedAt) :
      Step s (.ackAutoMerge a t archivedAt) (archived s t archivedAt)
  | mergeProducer (s : State) (a : SessionId) (t : TaskId) (h : CanMergeProducer s a t) :
      Step s (.mergeProducer a t) (updateTask s t { s.task t with producerMerged := true })
  | requeue (s : State) (a : SessionId) (t : TaskId)
      (hk : s.known t) (ha : rule_3_0_1 s a) (hr : (s.task t).phase = .returned)
      (hu : (s.task t).hasUnmerged = false) (h : (s.task t).resolution = .unfinished)
      (hn : (s.task t).awaitingAck = false) :
      Step s (.requeue a t) (updateTask s t { s.task t with phase := .queued })
  | sessionExit (s : State) (a : SessionId) :
      Step s (.sessionExit a) { s with authority := fun b => s.authority b ∧ b ≠ a }
  | workerInterrupted (s : State) (t : TaskId) (known : s.known t)
      (running : (s.task t).phase = .running) (live : (s.task t).process = .running) :
      Step s (.workerInterrupted t) (updateTask s t { s.task t with process := .interrupted })
  | workerCancelled (s : State) (t : TaskId) (known : s.known t)
      (running : (s.task t).phase = .running) :
      Step s (.workerCancelled t) (updateTask s t { s.task t with process := .cancelled })
  | recover (s : State) (a : SessionId) (t : TaskId) (h : CanRecover s a t) :
      Step s (.recover a t) (updateTask s t { s.task t with process := .running })
  | archive (s : State) (a : SessionId) (t : TaskId) (archivedAt : Nat) (h : CanArchive s a t)
      (hn : (s.task t).awaitingAck = false) (time : s.failures.clock ≤ archivedAt) :
      Step s (.archive a t archivedAt) (archived s t archivedAt)
  | publish (s : State) (p : TaskId) (h : s.publication p = .pending) :
      Step s (.publish p) { s with publication := fun k => if k = p then .published else s.publication k }
  | withdraw (s : State) (p : TaskId) (h : s.publication p ≠ .withdrawn) :
      Step s (.withdraw p) { s with publication := fun k => if k = p then .withdrawn else s.publication k }
  | verifyResult (s : State) (red : Bool) :
      Step s (.verifyResult red) { s with red := red }
  | pageHealth (s : State) (blind : Bool) :
      Step s (.pageHealth blind) { s with blind := blind }
  | observe (s : State) (t : TaskId) (evidence : FailureEvidence) :
      Step s (.observe t evidence)
        { s with failures := observeFailure s.failures s.includesRevision t evidence }
  | registerFollowup (s : State) (a : SessionId) (t : TaskId)
      (known : s.known t) (authority : rule_3_0_1 s a) (needsInput : PublicationFollowup s t)
      (unregistered : (s.task t).followup = false) :
      Step s (.registerFollowup a t) (updateTask s t { s.task t with followup := true })
  | closeFollowup (s : State) (a : SessionId) (t : TaskId)
      (known : s.known t) (authority : rule_3_0_1 s a) (registered : (s.task t).followup = true)
      (ready : FollowupInputsReady s t) (checked : s.followupChecked t) :
      Step s (.closeFollowup a t) (updateTask s t { s.task t with followup := false })

inductive Reachable : State → Prop where
  | initial (s : State) : Initial s → Reachable s
  | next {s s' : State} {e : Event} : Reachable s → Step s e s' → Reachable s'

/-! # 独立性质及证明

Lean 编译时逐项核验下列证明。
-/

def UniqueAuthority (s : State) : Prop :=
  ∀ a b, s.authority a → s.authority b → a = b

theorem initial_unique (s : State) (h : Initial s) : UniqueAuthority s := by
  intro a b ha _
  exact False.elim (h.2.1 a ha)

theorem transfer_unique (s : State) (a : SessionId) :
    UniqueAuthority (transferAuthority s a) := by
  intro b c hb hc
  change b = a at hb
  change c = a at hc
  exact hb.trans hc.symm

theorem step_preserves_unique {s s' : State} {e : Event}
    (h : Step s e s') (hu : UniqueAuthority s) : UniqueAuthority s' := by
  cases h with
  | userPrompt a _ => exact transfer_unique _ a
  | createTask => exact hu
  | dispatch => exact hu
  | deliver => exact hu
  | finishItem => exact hu
  | userReply => exact hu
  | review => exact hu
  | merge => exact hu
  | autoMerge => exact hu
  | ackAutoMerge => simpa only [UniqueAuthority, archived_authority] using hu
  | mergeProducer => exact hu
  | requeue => exact hu
  | sessionExit =>
      intro b c hb hc
      exact hu b c hb.1 hc.1
  | workerInterrupted => exact hu
  | workerCancelled => exact hu
  | recover => exact hu
  | archive => simpa only [UniqueAuthority, archived_authority] using hu
  | publish => exact hu
  | withdraw => exact hu
  | verifyResult => exact hu
  | pageHealth => exact hu
  | observe => exact hu
  | registerFollowup => exact hu
  | closeFollowup => exact hu

theorem reachable_unique {s : State} (h : Reachable s) : UniqueAuthority s := by
  induction h with
  | initial s h => exact initial_unique s h
  | next _ hs ih => exact step_preserves_unique hs ih

/-- 普通后台报红不影响合入门槛；独立于全站失明。 -/
theorem red_noninterference (a : SessionId) (t : TaskId) :
    rule_2_0_2 (fun s => CanMerge s a t) := by
  intro s
  rfl

/-- 即使其他合入前置成立，全站失明仍构成独立禁令。 -/
theorem blind_blocks_large_ui (s : State) (a : SessionId) (t : TaskId)
    (hb : s.blind = true) (hl : (s.task t).largeUi = true) : ¬ CanMerge s a t := by
  intro h
  have hg : rule_3_3_18 s t := h.2.1.2.2.2.2.1
  exact hg ⟨hb, hl⟩

/-- 合并效果不会改变会话或任务阶段。 -/
theorem merge_effect (s : State) (t : TaskId) (automatic : Bool) :
    rule_2_4_3 (s.task t) ((merged s t automatic).task t) := by
  simp [merged, rule_2_4_3]

/-- 无须预设任务场景：任意相互等待派发前置的两个未归档任务均无法派发。 -/
theorem cyclic_dispatch_blocked (s : State) (a : SessionId) (x y : TaskId)
    (hxy : s.dispatchDep x y) (hyx : s.dispatchDep y x)
    (hx : (s.task x).phase ≠ .archived) (hy : (s.task y).phase ≠ .archived) :
    ¬ CanDispatch s a x ∧ ¬ CanDispatch s a y := by
  constructor
  · intro h
    exact hy (h.2.2.2.2.1 y hxy)
  · intro h
    exact hx (h.2.2.2.2.1 x hyx)

/-- 一个闭合等待集合可以是任意规模；每个成员至少需要另一个尚未归档的成员。 -/
theorem blocked_dependency_set (s : State) (waiting : TaskId → Prop)
    (needsMember : ∀ t, waiting t → ∃ p, waiting p ∧ s.dispatchDep t p)
    (unfinished : ∀ t, waiting t → (s.task t).phase ≠ .archived) :
    ∀ a t, waiting t → ¬ CanDispatch s a t := by
  intro a t member dispatch
  obtain ⟨p, waitingFor, dependency⟩ := needsMember t member
  exact unfinished p waitingFor (dispatch.2.2.2.2.1 p dependency)

/-- 依赖撤回时无法派发；这不是全局无恢复路径的证明。 -/
theorem withdrawn_blocks_dispatch (s : State) (a : SessionId) (t p : TaskId)
    (hd : s.dispatchPublicationDep t p) (hw : s.publication p = .withdrawn) :
    ¬ CanDispatch s a t := by
  intro h
  have hg : rule_3_0_6 s t := h.2.2.2.2.2.1
  have hp := hg p hd
  rw [hw] at hp
  cases hp

/-- 存在初始状态，避免全部性质因初始状态为空而空洞成立。 -/
def emptyState : State := {
  task := fun _ => initialTask, known := fun _ => False,
  dispatcher := fun _ => False, authority := fun _ => False,
  dispatchDep := fun _ _ => False, mergeDep := fun _ _ => False,
  dispatchPublicationDep := fun _ _ => False, publicationDep := fun _ _ => False, publication := fun _ => .pending,
  red := false, blind := false }

theorem initial_exists : ∃ s, Initial s := by
  refine ⟨emptyState, ?_⟩
  refine ⟨?_, ?_, ?_⟩
  · intro t h
    exact False.elim h
  · intro a h
    exact h
  · intro d
    rfl

/-! ## 已构造的可达反例：互相等待的派发前置
这里展示一个通用定理的具体实例；自动枚举则见 DependencySearch.lean。
初始依赖关系允许循环，因为原文所检查的前置规则未在此模型中额外加入无环约束。
该例证明两条线不能派出，而不是证明生产系统不存在人工改依赖等解锁操作。
-/

def cycleState : State :=
  { emptyState with
    known := fun t => t = 0 ∨ t = 1,
    dispatcher := fun a => a = 0,
    executor := fun _ a => a = 1, correctCopy := fun _ _ => True,
    dispatchDep := fun t p => (t = 0 ∧ p = 1) ∨ (t = 1 ∧ p = 0) }

def cycleActive : State := transferAuthority cycleState 0

theorem cycle_initial : Initial cycleState := by
  refine ⟨?_, ?_, ?_⟩
  · intro t _
    exact ⟨rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl⟩
  · intro a h
    exact h
  · intro d
    rfl

theorem cycle_reachable : Reachable cycleActive := by
  exact Reachable.next (Reachable.initial cycleState cycle_initial)
    (Step.userPrompt cycleState 0 rfl)

theorem cycle_dispatch_blocked :
    ¬ CanDispatch cycleActive 0 0 ∧ ¬ CanDispatch cycleActive 0 1 := by
  apply cyclic_dispatch_blocked cycleActive 0 0 1
  · exact Or.inl ⟨rfl, rfl⟩
  · exact Or.inr ⟨rfl, rfl⟩
  · intro h
    change Phase.queued = Phase.archived at h
    cases h
  · intro h
    change Phase.queued = Phase.archived at h
    cases h

/-- 责任存在性是独立目标，不得用结构字段强制其成立。 -/
def PendingFollowup (s : State) (t : TaskId) : Prop :=
  (s.task t).followup = true

def FollowupHasOwner (s : State) : Prop :=
  ∀ t, s.known t → PendingFollowup s t → ∃ a, rule_3_0_1 s a

/-- 候选性质：即使当前会话退出，仍存在能够处理补核的当值会话。 -/
def Goal_followup_has_owner : Prop := ∀ s, Reachable s → FollowupHasOwner s

/-- 立即进展要求发生本线动作，全局仍可收到用户指令不算本线进展。 -/
def TaskAction (t : TaskId) : Event → Prop
  | .dispatch _ k | .deliver _ k _ | .review _ k _ | .merge _ k | .archive _ k _ => k = t
  | .finishItem _ k _ | .mergeProducer _ k | .requeue _ k | .autoMerge k | .ackAutoMerge _ k _ => k = t
  | .registerFollowup _ k | .closeFollowup _ k => k = t
  | .createTask _ k _ | .workerInterrupted k | .workerCancelled k | .recover _ k => k = t
  | _ => False

def Goal_local_progress : Prop :=
  ∀ s t, Reachable s → s.known t → (s.task t).phase ≠ .archived →
    ∃ e s', Step s e s' ∧ TaskAction t e

/-! ## 已证明的组合性质 -/

theorem dispatch_ignores_failures_and_verification
    (s : State) (a : SessionId) (t : TaskId) (queue : FailureQueue) (red blind : Bool) :
    CanDispatch { s with failures := queue, red := red, blind := blind } a t ↔
      CanDispatch s a t := Iff.rfl

theorem fast_failure_stops_both_merge_paths (s : State) (a : SessionId) (t : TaskId)
    (failed : ¬ QuickPassed s t) : ¬ CanMerge s a t ∧ ¬ CanAutoMerge s t := by
  constructor
  · intro h
    exact failed h.2.1.2.2.2.2.2.1
  · intro h
    exact failed h.1.2.2.2.2.2.1

theorem background_check_not_required (s : State) (t : TaskId) (c : CheckId)
    (background : ¬ s.foreground c) (notCommon : ¬ s.commonCheck c) :
    ¬ RequiredQuickCheck s t c := by
  intro required
  exact required.elim notCommon (fun project => background project.1)

theorem required_quick_failure_stops_merge (s : State) (a : SessionId) (t : TaskId) (c : CheckId)
    (required : RequiredQuickCheck s t c) (failed : ¬ s.checkPassed t c) :
    ¬ CanMerge s a t ∧ ¬ CanAutoMerge s t :=
  fast_failure_stops_both_merge_paths s a t (fun passed => failed (passed c required))

theorem check_change_blocks_automatic_merge (s : State) (t : TaskId)
    (changed : s.modifiesChecks t) : ¬ CanAutoMerge s t :=
  fun allowed => allowed.2.2.2.2 changed

theorem actor_without_role_cannot_handle_taskbook
    (s : State) (a : SessionId) (t : TaskId)
    (hd : ¬ DispatcherOnDuty s a) (he : ¬ ExecutorOnTask s a t) :
    ∀ action, ¬ CanWriteTaskbook s a t action := by
  intro action
  cases action <;> simp [CanWriteTaskbook, hd, he]

theorem recover_requires_interrupted_worker {s next : State} {a : SessionId} {t : TaskId}
    (h : Step s (.recover a t) next) :
    (s.task t).process = .interrupted ∧
    next.task t = { s.task t with process := .running } := by
  cases h
  have before : CanRecover s a t := by assumption
  exact ⟨before.2.2.2.2, updateTask_same _ _ _⟩

theorem cancelled_worker_cannot_recover {s next : State} {a : SessionId} {t : TaskId}
    (cancelled : (s.task t).process = .cancelled) :
    ¬ Step s (.recover a t) next := by
  intro h
  have interrupted := (recover_requires_interrupted_worker h).1
  rw [cancelled] at interrupted
  cases interrupted

theorem split_archive_requires_successor {s next : State} {a : SessionId} {t : TaskId} {atTime : Nat}
    (step : Step s (.archive a t atTime) next ∨ Step s (.ackAutoMerge a t atTime) next)
    (split : (s.task t).resolution = .split) :
    ∃ k, k ≠ t ∧ s.known k ∧ (s.task k).sourceTask = some t := by
  rcases step with step | step <;> cases step
  all_goals
    have allowed : CanArchive s a t := by assumption
    exact allowed.2.2.2 split

theorem archived_phase_is_permanent {s next : State} {e : Event} {t : TaskId}
    (step : Step s e next) (known : s.known t) (closed : (s.task t).phase = .archived) :
    (next.task t).phase = .archived := by
  have update : ∀ k v, (k = t → v.phase = .archived) →
      ((updateTask s k v).task t).phase = .archived := by
    intro k v same
    by_cases eq : k = t
    · subst k
      simpa only [updateTask_same] using same rfl
    · simpa only [updateTask_other _ _ _ _ (Ne.symm eq)] using closed
  have archive : ∀ k time, ((archived s k time).task t).phase = .archived := by
    intro k time
    unfold archived
    split <;> exact update k _ (fun _ => rfl)
  cases step with
  | createTask a k parent permission =>
    apply update
    intro equal
    subst k
    exact False.elim (permission.2.1 known)
  | dispatch a k permission =>
    apply update
    intro equal
    subst k
    cases closed.symm.trans permission.2.2.1
  | deliver a k d permission =>
    apply update
    intro equal
    subst k
    cases closed.symm.trans permission.2.2.1
  | requeue a k _ _ returned _ _ _ =>
    apply update
    intro equal
    subst k
    cases closed.symm.trans returned
  | archive _ k time _ _ _ | ackAutoMerge _ k time _ _ _ => exact archive k time
  | _ =>
    first
    | exact closed
    | apply update
      intro equal
      subst_vars
      exact closed

theorem worker_cannot_change_contract_without_dispatch_authority
    (s : State) (a : SessionId) (t : TaskId) (hd : ¬ DispatcherOnDuty s a) :
    ¬ CanWriteTaskbook s a t .contractText ∧ ¬ CanWriteTaskbook s a t .appendRound :=
  ⟨hd, hd⟩

theorem pending_blocks_only_dependent_items
    (s : State) (t : TaskId) (blocked ready : ItemId) (decision : DecisionId)
    (pending : s.answer decision = .pending)
    (depends : s.dependsOnAnswer t blocked decision)
    (independent : ∀ d, ¬ s.dependsOnAnswer t ready d)
    (outstanding : s.outstanding t ready) (otherwiseReady : ¬ s.otherBlock t ready) :
    ¬ ItemReady s t blocked ∧ ItemReady s t ready ∧ ¬ CanStop s t := by
  have canWork : ItemReady s t ready :=
    ⟨outstanding, otherwiseReady, fun d dependency => False.elim (independent d dependency)⟩
  refine ⟨?_, canWork, fun stops => stops ready canWork⟩
  intro enabled
  have approved := enabled.2.2 decision depends
  rw [pending] at approved
  cases approved

theorem stopped_delivery_implies_no_runnable_item
    {s next : State} {a : SessionId} {t : TaskId}
    (step : Step s (.deliver a t .stopped) next) :
    ¬ ∃ i, ItemReady s t i := by
  cases step
  rintro ⟨i, ready⟩
  have permission : CanDeliver s a t .stopped := by assumption
  exact permission.2.2.2.2 rfl i ready

theorem repaired_archive_clears_old_evidence
    (s : State) (t : TaskId) (revision : Revision) (archivedAt : Nat)
    (repair : (s.task t).repair = some revision) (integrated : (s.task t).integrated = true) :
    (archived s t archivedAt).failures.current t = none ∧
    (archived s t archivedAt).failures.retired t = some (archivedAt, revision) ∧
    (archived s t archivedAt).failures.history = s.failures.history := by
  simp [archived, repair, integrated, retireFailure]

theorem archive_step_retires_repaired_failure {s next : State} {a : SessionId} {t : TaskId}
    {revision : Revision} {archivedAt : Nat}
    (step : Step s (.archive a t archivedAt) next ∨ Step s (.ackAutoMerge a t archivedAt) next)
    (repair : (s.task t).repair = some revision) (integrated : (s.task t).integrated = true) :
    next.failures.current t = none ∧ next.failures.retired t = some (archivedAt, revision) := by
  have cleared := repaired_archive_clears_old_evidence s t revision archivedAt repair integrated
  rcases step with step | step <;> cases step <;> exact ⟨cleared.1, cleared.2.1⟩

theorem archive_does_not_register_followup (s : State) (t : TaskId) (archivedAt : Nat) :
    ((archived s t archivedAt).task t).followup = (s.task t).followup := by
  rw [archived_task]

theorem old_or_unfixed_observation_keeps_queue
    (q : FailureQueue) (includes : Revision → Revision → Prop)
    (t : TaskId) (evidence : FailureEvidence) (cutoff : Nat) (repair : Revision)
    (retired : q.retired t = some (cutoff, repair))
    (stale : evidence.observedAt ≤ cutoff ∨ ¬ includes evidence.source repair) :
    (observeFailure q includes t evidence).current t = q.current t ∧
      (observeFailure q includes t evidence).history t evidence := by
  have excluded : ¬ NewFailure q includes t evidence := by
    simp only [NewFailure, retired]
    exact fun h => stale.elim (fun before => Nat.not_lt_of_ge before h.1) (fun missing => missing h.2)
  simp [observeFailure, excluded]

theorem fresh_observation_creates_actionable_evidence
    (q : FailureQueue) (includes : Revision → Revision → Prop)
    (t : TaskId) (evidence : FailureEvidence) (cutoff : Nat) (repair : Revision)
    (retired : q.retired t = some (cutoff, repair))
    (fresh : cutoff < evidence.observedAt) (fixedSource : includes evidence.source repair) :
    (observeFailure q includes t evidence).current t = some evidence := by
  have admitted : NewFailure q includes t evidence := by
    simp [NewFailure, retired, fresh, fixedSource]
  simp [observeFailure, admitted]

theorem observations_keep_prior_evidence
    (q : FailureQueue) (includes : Revision → Revision → Prop)
    (t oldTask : TaskId) (evidence old : FailureEvidence) (prior : q.history oldTask old) :
    (observeFailure q includes t evidence).history oldTask old := Or.inl prior

/-! ## 可达反例与尚未解决的性质 -/

theorem local_progress_false : ¬ Goal_local_progress := by
  intro claimed
  have openTask : (cycleActive.task 0).phase ≠ .archived := by decide
  obtain ⟨e, next, step, same⟩ := claimed cycleActive 0 cycle_reachable (Or.inl rfl) openTask
  cases step with
  | dispatch a t permission =>
    change t = 0 at same
    subst t
    exact (cyclic_dispatch_blocked cycleActive a 0 1 (Or.inl ⟨rfl, rfl⟩)
      (Or.inr ⟨rfl, rfl⟩) openTask (by decide)).1 permission
  | userPrompt | userReply | sessionExit | publish | withdraw | verifyResult | pageHealth | observe => exact same
  | createTask a t parent permission =>
    change t = 0 at same
    subst t
    exact permission.2.1 (Or.inl rfl)
  | workerInterrupted _ _ running _ | workerCancelled _ _ running => cases running
  | recover _ _ permission => cases permission.2.2.1
  | deliver _ _ _ permission => cases permission.2.2.1
  | finishItem _ _ _ _ _ running => cases running
  | review _ _ _ _ _ returned => cases returned
  | merge _ _ permission => cases permission.2.1.2.2.1
  | autoMerge _ permission => cases permission.1.2.2.1
  | mergeProducer _ _ permission => cases permission.2.1.2.2.1
  | requeue _ _ _ _ returned _ _ _ => cases returned
  | archive _ _ _ permission _ _ | ackAutoMerge _ _ _ permission _ _ => cases permission.2.2.1.1
  | registerFollowup _ _ _ _ need _ => cases need.1
  | closeFollowup _ _ _ _ registered _ _ => cases registered

def followupInitial : State :=
  { emptyState with
    known := fun t => t = 0, dispatcher := fun a => a = 0,
    executor := fun _ a => a = 1, correctCopy := fun _ _ => True,
    followupPublicationDep := fun _ p => p = 0, followupChecked := fun _ => True }

theorem followup_without_owner_reachable :
    ∃ s, Reachable s ∧ PendingFollowup s 0 ∧ s.known 0 ∧
      (¬ ∃ a, DispatcherOnDuty s a) ∧ s.dispatcher 0 ∧ FollowupInputsReady s 0 ∧
      s.followupChecked 0 := by
  let active := transferAuthority followupInitial 0
  let running := updateTask active 0
    { active.task 0 with phase := .running, sessionOpen := true, process := .running, rounds := 1 }
  let returned := updateTask running 0
    { running.task 0 with delivery := .done, hasUnmerged := true, phase := .returned }
  let integrated := merged returned 0 false
  let reviewed := updateTask integrated 0 { integrated.task 0 with resolution := .publicationOnly }
  let closed := archived reviewed 0 0
  let registered := updateTask closed 0 { closed.task 0 with followup := true }
  let published :=
    { registered with publication := fun p => if p = 0 then .published else registered.publication p }
  let exited := { published with authority := fun a => published.authority a ∧ a ≠ 0 }
  have hInitial : Initial followupInitial := by
    exact ⟨fun _ _ => ⟨rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl⟩, fun _ h => h, fun _ => rfl⟩
  have hActive : Reachable active := .next (.initial _ hInitial) (.userPrompt _ _ rfl)
  have hDispatch : CanDispatch active 0 0 := by
    refine ⟨rfl, ⟨rfl, rfl⟩, rfl, by change 0 < 20; decide, fun _ h => False.elim h, fun _ h => False.elim h,
      trivial, ⟨[], rfl, by simp⟩, 1, rfl, trivial⟩
  have hRunning : Reachable running := .next hActive (.dispatch active 0 0 hDispatch)
  have hDelivery : CanDeliver running 1 0 .done := by
    exact ⟨rfl, ⟨rfl, trivial, rfl, rfl⟩, rfl, fun _ _ => trivial, fun h => by cases h⟩
  have hReturned : Reachable returned := .next hRunning (.deliver running 1 0 .done hDelivery)
  have visible : rule_3_3_18 returned 0 := by
    rintro ⟨blind, _⟩
    cases blind
  have hMerge : CanMerge returned 0 0 := by
    refine ⟨⟨rfl, rfl⟩, ⟨rfl, by change Phase.returned ≠ .archived; decide, rfl,
      fun _ h => False.elim h, visible, fun _ _ => trivial, fun h => False.elim h⟩, ?_⟩
    intro impossible
    cases impossible
  have hIntegrated : Reachable integrated := .next hReturned (.merge returned 0 0 hMerge)
  have hReviewed : Reachable reviewed :=
    .next hIntegrated (.review integrated 0 0 .publicationOnly rfl ⟨rfl, rfl⟩ rfl)
  have hArchive : CanArchive reviewed 0 0 :=
    ⟨rfl, ⟨rfl, rfl⟩, ⟨rfl, Or.inr (Or.inr (Or.inl ⟨rfl, rfl⟩))⟩, fun h => by cases h⟩
  have hClosed : Reachable closed := .next hReviewed (.archive reviewed 0 0 0 hArchive rfl (by decide))
  have hRegistered : Reachable registered :=
    .next hClosed (.registerFollowup closed 0 0 rfl ⟨rfl, rfl⟩ ⟨rfl, 0, rfl⟩ rfl)
  have hPublished : Reachable published := .next hRegistered (.publish registered 0 rfl)
  refine ⟨exited, .next hPublished (.sessionExit published 0), rfl, rfl, ?_, rfl, ?_, trivial⟩
  · rintro ⟨a, _, held, exitedSession⟩
    exact exitedSession held
  · intro p target
    change p = 0 at target
    subst p
    rfl

theorem followup_has_owner_false : ¬ Goal_followup_has_owner := by
  intro goal
  obtain ⟨s, reached, pending, known, noOwner, _⟩ := followup_without_owner_reachable
  exact noOwner (goal s reached 0 known pending)

/-- 可执行性：发布、当值会话和核对证据齐备时有一个合规的关闭动作。 -/
def Goal_followup_can_close : Prop :=
  ∀ s t, Reachable s → s.known t → PendingFollowup s t → FollowupInputsReady s t →
    s.followupChecked t → (∃ a, DispatcherOnDuty s a) →
    ∃ a next, Step s (.closeFollowup a t) next ∧ ¬ PendingFollowup next t

theorem published_followup_can_close : Goal_followup_can_close := by
  rintro s t _ known pending published checked ⟨a, dispatcher⟩
  refine ⟨a, _, Step.closeFollowup s a t known dispatcher pending published checked, ?_⟩
  simp [PendingFollowup]

theorem close_step_resolves_followup {s next : State} {a : SessionId} {t : TaskId}
    (closes : Step s (.closeFollowup a t) next) : ¬ PendingFollowup next t := by
  cases closes
  simp [PendingFollowup]

/-- 候选活性：前置持续满足的补核最终得到处理。未预先约束调度选择。 -/
def Goal_followup_eventually_resolved : Prop :=
  ∀ (state : Nat → State) (event : Nat → Event) (start : Nat) (t : TaskId),
    Reachable (state start) → (∀ n, Step (state n) (event n) (state (n + 1))) →
    PendingFollowup (state start) t →
    (∀ n, start ≤ n → FollowupInputsReady (state n) t ∧
      (state n).followupChecked t ∧ ∃ a, DispatcherOnDuty (state n) a) →
    ∃ finish, start < finish ∧ ¬ PendingFollowup (state finish) t

theorem followup_can_starve : ¬ Goal_followup_eventually_resolved := by
  intro goal
  obtain ⟨s, reached, pending, _, _, appointed, published, checked⟩ := followup_without_owner_reachable
  let active := transferAuthority s 0
  have transfer : transferAuthority active 0 = active := rfl
  have step : Step active (.userPrompt 0) active :=
    transfer ▸ Step.userPrompt active 0 appointed
  have hActive : Reachable active := .next reached (.userPrompt s 0 appointed)
  obtain ⟨_, _, done⟩ := goal (fun _ => active) (fun _ => .userPrompt 0) 0 0
    hActive (fun _ => step) pending (fun _ _ => ⟨published, checked, 0, appointed, rfl⟩)
  exact done pending

/-- 对任一固定事件，若从某时刻起持续存在允许的下一步，该事件最终会发生。
    公平性是执行的额外假设，不由当前工作流条款自动保证。 -/
def WeaklyFair (state : Nat → State) (event : Nat → Event) : Prop :=
  ∀ start action,
    (∀ n, start ≤ n → ∃ next, Step (state n) action next) →
    ∃ n, start ≤ n ∧ event n = action

theorem fair_followup_resolution (state : Nat → State) (event : Nat → Event)
    (start : Nat) (t : TaskId) (a : SessionId)
    (steps : ∀ n, Step (state n) (event n) (state (n + 1)))
    (fair : WeaklyFair state event)
    (pending : PendingFollowup (state start) t)
    (requirements : ∀ n, start ≤ n → (state n).known t ∧ DispatcherOnDuty (state n) a ∧
      FollowupInputsReady (state n) t ∧ (state n).followupChecked t) :
    ∃ finish, start < finish ∧ ¬ PendingFollowup (state finish) t := by
  apply Classical.byContradiction
  intro never
  have alwaysPending : ∀ n, start ≤ n → PendingFollowup (state n) t := by
    intro n lower
    by_cases atStart : start = n
    · simpa [← atStart] using pending
    · exact Classical.byContradiction (fun notPending => never ⟨n, by omega, notPending⟩)
  obtain ⟨n, lower, scheduled⟩ := fair start (.closeFollowup a t) (by
    intro n lower
    obtain ⟨known, authorized, received, checked⟩ := requirements n lower
    exact ⟨_, Step.closeFollowup (state n) a t known authorized (alwaysPending n lower) received checked⟩)
  have closes := steps n
  rw [scheduled] at closes
  exact never ⟨n + 1, by omega, close_step_resolves_followup closes⟩

/-- OPEN：当值会话允许交接时，事件级弱公平能否保证后补核活性。
    这里保留原调度假设供进一步分析。任务创建、前置调整的总体活性另待形式化。 -/
def Goal_fair_followup_across_handoffs : Prop :=
  ∀ (state : Nat → State) (event : Nat → Event), WeaklyFair state event →
    ∀ start t, Reachable (state start) → (∀ n, Step (state n) (event n) (state (n + 1))) →
    PendingFollowup (state start) t →
    (∀ n, start ≤ n → FollowupInputsReady (state n) t ∧
      (state n).followupChecked t ∧ ∃ a, DispatcherOnDuty (state n) a) →
    ∃ finish, start < finish ∧ ¬ PendingFollowup (state finish) t

#print axioms reachable_unique
#print axioms red_noninterference
#print axioms blind_blocks_large_ui
#print axioms merge_effect
#print axioms cyclic_dispatch_blocked
#print axioms initial_exists
#print axioms cycle_reachable
#print axioms cycle_dispatch_blocked
#print axioms withdrawn_blocks_dispatch
#print axioms pending_blocks_only_dependent_items
#print axioms repaired_archive_clears_old_evidence
#print axioms old_or_unfixed_observation_keeps_queue
#print axioms fresh_observation_creates_actionable_evidence
#print axioms local_progress_false
#print axioms followup_has_owner_false
#print axioms followup_can_starve
#print axioms fair_followup_resolution
#print axioms recover_requires_interrupted_worker
#print axioms split_archive_requires_successor
#print axioms archived_phase_is_permanent

end ShiftBoss
