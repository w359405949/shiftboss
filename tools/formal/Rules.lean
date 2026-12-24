import Lean

set_option warningAsError true

/-!
# ShiftBoss 工作流核心规则（Lean 单源）

本文件是工作流核心规则（职责定位、双方行为准则、权限边界与状态流转）的唯一规则源：
- 下文的 `@original` 块定义 `§1`–`§5` 的规范正文，经 `tools/formal/export_markdown.py` 导出到
  `src/shiftboss/docs/README.md`；
- 工具入口、目录布局、日常 CLI 参数、通用开发约束（`§6`）与文档写法（`§7`）移出本文件，
  独立维护在 `src/shiftboss/docs/OPERATIONS.md`；
- 紧随核心条款的 `@clause` 与原生 Lean 声明构成形式化投影模型，用于协助验证规则逻辑、
  安全不变量与活性假设，不负责验证 Python 工具实现。PARTIAL 表示仅表达该条的一部分。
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
  parked : Bool := false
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
  todoWakeup : TaskId → Prop := fun _ => False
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

/-- 初始条件不预设依赖无环，也不预设存在甲方。 -/
def Initial (s : State) : Prop :=
  (∀ t, s.known t →
    (s.task t).phase = .queued ∧ (s.task t).rounds = 0 ∧
    (s.task t).hasUnmerged = false ∧ (s.task t).sessionOpen = false ∧
    (s.task t).resolution = .unfinished ∧ (s.task t).followup = false ∧
    (s.task t).producerMerged = false ∧ (s.task t).integrated = false ∧
    (s.task t).awaitingAck = false ∧ (s.task t).process = .inactive ∧
    (s.task t).parked = false) ∧ (∀ a, ¬ s.authority a) ∧
    (∀ d, s.answer d = .pending)

/-- 只更新指定任务；其他状态维度不变。 -/
def updateTask (s : State) (t : TaskId) (v : Task) : State :=
  { s with task := fun k => if k = t then v else s.task k }

@[simp] theorem updateTask_same (s : State) (t : TaskId) (v : Task) :
    (updateTask s t v).task t = v := by simp [updateTask]

@[simp] theorem updateTask_other (s : State) (t k : TaskId) (v : Task)
    (h : k ≠ t) : (updateTask s t v).task k = s.task k := by
  simp [updateTask, h]

/-! # 核心规则原文及形式化定义

`@original` 划定导出到 `src/shiftboss/docs/README.md` 的工作流规范正文；
`@clause` 标记已接入本版数学语义的条款范围，由下方原生 Lean 声明表达。
-/

/-! @original intro

# 代理协作工作流

Git Feature Branch Workflow：甲方负责快速验收、合并与派发，验证在后台常驻运行，**报红不阻断合并**。
本文档仅定义工作流规则（职责、权限与状态流转）；工具入口、目录布局、CLI 参数与文档写法见 [OPERATIONS.md](OPERATIONS.md)，项目专有约束见项目文档。
身份由用户或派发指定：甲方是用户指定承担派活的会话；乙方是 `shiftboss dispatch` 派出、在「你的工作副本」工作的会话。未指定身份者不按第 3、4 节行事。

**甲方两条底线：** 需用户拍板或补充的事项登记进简报后继续主线，不挂起等回复（2.1 第 7 条）；验收只做基本快速检查，耗时细查转后台脚本或核对线（2.1 第 5 条）。

-/

/-! @original 1

## 1. 对应关系

| 标准流程 | 本工作流 |
| --- | --- |
| issue | 任务书 `shiftboss/plans/<动词>-<对象>/` |
| feature branch | `codex/<任务书名>` |
| checkout | 工作副本，一份任务书独占一个 |
| pull request | 交回 `delivery.md` |
| code review | 核对：甲方做基本快速检查，细查交后台或核对线 |
| CI | 常驻验证 |
| 关闭 issue | 归档至 `shiftboss/plans/archive/` |

-/

/-! @original 1.1

### 1.1 任务书

| 文件 | 内容 | 写权 |
| --- | --- | --- |
| `meta.json` | 表头事实 | 只经工具修改 |
| `contract.md` | 合同，含「派发与交付」条款 | 甲方 |
| `draft.md` | 草案本体（仅 `rfc` 子类型） | 甲方读写 / 乙方只读 |
| `proof.lean` | 精简 Lean 形式化证明（仅 `rfc` 阶段二，不跑实机验证） | 甲方读写 / 乙方只读 |
| `rounds.md` | 各轮交代 | 甲方追加 |
| `delivery.md` | 交回 | 乙方，每轮重写 |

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

/-! @original 1.1.2

2. 同一份任务书多轮时，在同一分支追加提交。
-/

/-! @original 1.1.3

3. 存量单文件任务书仍可使用，下次派活时迁移。
-/

/-! @original 1.1.4

4. `taskbook set` 列表字段（前置、快速检查等）须为合法 JSON 字符串数组，非法输入写入前拒绝；格式见 [OPERATIONS.md](OPERATIONS.md)。
5. 常规任务书（非 `rfc`）仅作纯粹**执行记录**（目标、判据、轮次交代与交付证据），不混杂方案推演（方案共审归 `rfc` 与正式 RFC）；发起常规任务书不强制绑定前置 `rfc`。

-/

/-! @original 2

## 2. 双方共守

-/

/-! @original 2.0

### 2.0 节奏

-/

/-! @original 2.0.1

1. 敏捷分工：乙方写代码并推送，甲方快速验收并合并，全量验证交后台常驻运行。
-/

/-! @original 2.0.2

2. 开发、提交、合并与常驻验证并行；提交与合并仅跑快速检查，合并后立即推送。
-/

/-! @clause 2.0.2
PARTIAL / INTEGRATED — 常驻验证的速度不是合入前置。
-/
/-- 对给定合入许可谓词，后台普通报红不得改变其真值。 -/
def rule_2_0_2 (permission : State → Prop) : Prop :=
  ∀ s : State, permission { s with red := true } ↔ permission { s with red := false }

/-! @original 2.0.3

3. 常驻验证按最新提交成批推进，不逐提交爬。
-/

/-! @original 2.0.4

4. 合并冲突撤回打回原线重合并；验证报红另开修复线，不阻断合并。
-/

/-! @clause 2.0.4
PARTIAL / INTEGRATED — 仅报红非阻断部分复用 2.0.2；冲突撤回、打回和修复线未建模。
-/

/-! @original 2.0.5

5. 验证与派生物滞后属常态，由常驻验证批量补齐；合并路径不放耗时步骤。
-/

/-! @original 2.0.6

6. 能由工具判定的检查交给工具，不以人工通读或全库搜引用代劳；已授权的清理/迁移直接执行，沿现成编译、构建或加载的真实报错定位修正，不为假设风险追加检查矩阵。

-/

/-! @original 2.1

### 2.1 甲方

-/

/-! @original 2.1.1

1. 职责是提需求、定优先级、验收，不是技术负责人。
-/

/-! @original 2.1.2

2. 任务书只写「要成立什么」「怎么算做到」，并列出现成件；未列出而被重复实现的，责任在甲方。
-/

/-! @original 2.1.3

3. 不写「怎么做」。**例外**：架构约束由甲方写死。
-/

/-! @original 2.1.4

4. 细节有分歧而无冲突时，以乙方为准；对错以检查结果为准。
-/

/-! @original 2.1.5

5. 验收只做基本快速检查（核对提交、范围、关键改动与已有证据），不把自述当结果，也不亲自重跑整套判据；耗时复现、遍历与细查交后台脚本或独立核对线。
-/

/-! @original 2.1.6

6. 不写业务代码：再小改动也派任务书。**例外**：用户明确要求甲方自改；shiftboss 自身见 3.1 第 2 条。
-/

/-! @clause 2.1.6
PARTIAL / INTEGRATED — 项目实现归乙方；用户明确要求时，甲方可直接改；
ShiftBoss 工具由甲方维护。审批、工作副本和身份分别表达。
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

7. 需用户拍板的事用 `shiftboss ask` 记入简报「待你定」，缺用户现场数据/证据用 `shiftboss need` 记入「待你补充」；两者均立即返回，严禁调用交互式问答等待回复，登记后只搁置依赖项、主线照常推进，不把超时或未回复当批准。
-/

/-! @clause 2.1.7
PARTIAL / INTEGRATED — 明确批准解除所依赖的用户裁定。裁定登记、所需证据
与其他阻塞的取得过程仍以环境事实表达。
-/
def ItemReady (s : State) (t : TaskId) (i : ItemId) : Prop :=
  s.outstanding t i ∧ ¬ s.otherBlock t i ∧
    (∀ d, s.dependsOnAnswer t i d → s.answer d = .approved)

/-! @original 2.1.8

8. 合同与交代只写本线目标与判据，不写名额、并发或他线调度状况。

-/

/-! @original 2.1.9

9. 派发前须填表头「快速检查」（仅列所需已登记快检名，无额外项填 `[]`）；缺项、未知项或误填常驻验证项均拒派。
10. **用户动手操作格式**：需用户本人执行的命令，直接给可直接复制执行、每条附简短 `#` 注释的命令清单，不在代码块外重复解释或混入散文；给出前须核实运行时契约确保按序可执行。

-/

/-! @clause 2.1.9
PARTIAL / INTEGRATED — 缺清单或清单含非前台项拒派。登记、命令和路径匹配是独立输入。
-/
def ValidQuickList (s : State) (t : TaskId) : Prop :=
  ∃ checks, s.checkList t = some checks ∧ ∀ c ∈ checks, s.foreground c

/-! @original 2.2

### 2.2 乙方

-/

/-! @original 2.2.1

1. 实现方式与结构由乙方决定；合同未写死的即归乙方。检查与测试只在 [DONE.md](DONE.md) 第 2 节允许的范围内由乙方决定。
-/

/-! @clause 2.2.1
PARTIAL / INTEGRATED — 任务实现属于乙方。具体实现取舍以及 DONE 的判定待建模。
-/

/-! @original 2.2.2

2. 拿不准的自行决断并写明理由；仅「用户取舍 / 须偏离架构 / 证据无法取得 / 新旧能力冲突」四类标待议，其余条目继续做完，全被阻塞才停下交回。
   **例外**：因常驻验证未通过而缺失发布物不算证据无法取得，该条记「待发布后补」，其余做完再交回。
-/

/-! @clause 2.2.2
PARTIAL / INTEGRATED — 只有剩余事项全阻塞才可停下。发布后补通过独立核对结论表达；
条目级缺发布物的分类仍未建模。
-/
def CanStop (s : State) (t : TaskId) : Prop := ∀ i, ¬ ItemReady s t i

/-! @original 2.2.3

3. 任务书前提与事实冲突时，以事实为准并写明冲突。
-/

/-! @original 2.2.4

4. 不得编造：查不到的标未确认；不得放宽或删改断言；不得伪造判据回显。
-/

/-! @original 2.2.5

5. 停下时同样提交并推送。
-/

/-! @original 2.2.6

6. 不在会话里提问或等待回复（甲方不看会话）；需裁定项标待议写入交回并推送。
-/

/-! @clause 2.2.6
PARTIAL / INTEGRATED — 乙方通过条目和交回记录待议；模型只给用户答复事件更新批准状态。
甲方向用户登记答复请求的入口尚未建模。
-/

/-! @original 2.2.7

7. 关联文档与项目架构依据冲突时以架构依据为准，不改该文档，在交回「文档冲突」写明路径与冲突点。
-/

/-! @original 2.2.8

8. 新增、修改功能与解决合并冲突都不得让已有功能回退。
-/

/-! @original 2.2.9

9. 不暂停、不终止本线以外的进程（常驻验证、其他乙方）；测量条件做不到时如实记录。
-/

/-! @original 2.2.10

10. 交回可用中/英文，机读标记照写：`执行状态：进展／完成／停下`（或 `Status: progress／done／stopped`）、`待议`（或 `PENDING`）；合同状态行仅改状态词。

-/

/-! @original 2.3

### 2.3 冲突

-/

/-! @original 2.3.1

1. 交回分支须能无冲突合入 main（4.1 第 8 步）；hub 拒收冲突推送（`停下` 除外）。
-/

/-! @original 2.3.2

2. 合并遇非派生物冲突时 `shiftboss merge` 自动撤回，甲方追加交代打回原线重合并（不记返工）。
-/

/-! @original 2.3.3

3. 乙方解冲突时权威内容逐块合并、不得令已有功能回退；派生物整包取 main 一边由常驻验证重算。
-/

/-! @original 2.3.4

4. 乙方无法确定的冲突取舍交回标待议，在交回写明两边各自的意图。

-/

/-! @original 2.4

### 2.4 生命周期

-/

/-! @original 2.4.1

1. 目标须有可达的完成状态：合同各条判据全部成立即做完。
-/

/-! @clause 2.4.1
PARTIAL / INTEGRATED — 合同完成需要全部判据成立。
投影：Resolution.complete 是经核对成立的外部事实，不是交回自述。
-/
def rule_2_4_1 (x : Task) : Prop := x.resolution = .complete

/-! @original 2.4.2

2. 乙方每做完一段即提交推送，接着做下一段；全部条目完成或剩余条目均被具体阻塞时停下。推送一次不算结束。
-/

/-! @original 2.4.3

3. 每个推送的提交各自核对、各自合并；合并不关会话、不归档。
-/

/-! @clause 2.4.3
PARTIAL / INTEGRATED — 合入不是关闭会话或归档。
-/
def rule_2_4_3 (before after : Task) : Prop :=
  after.sessionOpen = before.sessionOpen ∧ after.phase = before.phase

/-! @original 2.4.4

4. 每次推送在 `delivery.md` 顶部标明 `执行状态：进展／完成／停下`，甲方据此续派、收摊或裁定，不看会话猜。
-/

/-! @original 2.4.5

5. 做偏或条目分裂为未预见的独立子问题时，乙方停下并附拆分建议（目标与判据）；合同原列的多个独立条目不算分裂。
-/

/-! @original 2.4.6

6. 甲方把拆分落成新任务书，表头 `来源` 指回原任务书。
-/

/-! @clause 2.4.6
PARTIAL / INTEGRATED — 拆出的任务记录原任务身份，拆分归档前至少有一条来源明确的新线。
拆分是否完整覆盖剩余合同条目待建模。
-/
def SplitHasSuccessor (s : State) (t : TaskId) : Prop :=
  (s.task t).resolution = .split → ∃ k, k ≠ t ∧ s.known k ∧ (s.task k).sourceTask = some t

/-! @original 2.4.7

7. 甲方确认完成或已拆分后，将新确立规则写入对应文档，再 `shiftboss merge --done` 关会话归档。交回已全合、仅剩「待发布后补」的当即归档（不阻断自动合入、不生成待办）；核对后决定不合的保留分支直接归档。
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

9. 调度状态（甲方写在表头）与执行状态（乙方写在交回顶部）对称；会话与提交由收件箱现算。

-/

/-! @original 3

## 3. 甲方

-/

/-! @original 3.0

### 3.0 基础设施

-/

/-! @original 3.0.0

0. shiftboss（包与本目录）由甲方直接维护并向用户汇报；协议缺工具入口时补最小实现，一次性人工处置须标明边界，不得逐轮兜底。
-/

/-! @original 3.0.1

1. 甲方不跑生成、全量测试或打包。多甲方会话冲突由 UserPromptSubmit 钩子仲裁：仅用户最后对话的会话持派活权，其余会话被拒即退出。
-/

/-! @clause 3.0.1
PARTIAL / INTEGRATED — 最新用户指定的甲方会话持有权限，其他会话不得派活或合入。
-/
def rule_3_0_1 (s : State) (a : SessionId) : Prop :=
  DispatcherOnDuty s a

def transferAuthority (s : State) (a : SessionId) : State :=
  { s with authority := fun b => b = a }

/-! @original 3.0.2

2. 门铃保持在听，响铃后查收件箱，进程意外退出才重挂（参数见 [OPERATIONS.md](OPERATIONS.md)）。
   **退出判据**：本轮可办事项处理完、其余仅等待乙方/发布/用户时，立即结束当前回复交由门铃唤醒；严禁 `sleep`、轮询收件箱、反复读门铃日志或登记重复待办。
-/

/-! @original 3.0.3

3. 常规心跳先跑 `shiftboss inbox list`（处理含 `⚠` 的全部交回）与 `shiftboss recover --check`（发现意外中断用 `recover` 接回，不以久未推送判中断、不恢复用户取消轮次）。
   **10 分钟乙方专项心跳**：只要有在途任务，额外挂 10 分钟定时任务（禁 `sleep`），每次**仅运行 `shiftboss worker-heartbeat`**，严禁顺带做重型业务巡检；返回 `VERDICT: ALL_CLEAR_CANCEL_TIMER` 立即撤销。
   **在跑为零核漏派**：在跑为 0 而阶段目标未完时，核对是否遗漏续派或新任务，可办事项当轮推进。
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

/-! @original 3.0.5

5. 每次回复结束钩子把 `shiftboss brief` 落盘至 `BRIEF.md` 作为统一现场（不另写交接文件）。甲方在途跟进用 `shiftboss todo` 登记（可带触发条件及关联多线，不代替任务书前后置）；首行「该你处理」须在收尾前逐项办结或说明暂缓理由（暂缓无主工具闸红须登记带条件待办并写票号）。
   **及时回收待办**：`after` 仅为提醒时间非禁止提前处理的闸；条件已满足或已被后续任务接续的旧待办当轮关闭，每条未完成待办写清真实缺口。
-/

/-! @original 3.0.6

6. 常驻验证按 `shiftboss.toml` 启停（`shiftboss verify start/stop`），不阻断合并；报红入收件箱成批认领修复，修复合入归档后旧红退出（含修复版本再红按新问题分诊）。可重建产物写共用 `out/`；依赖发布物的任务在派发前置写 `publish:<提交>`；批量失败可派 `triage` 分诊但不代甲方核对归属。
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

7. 项目根缺 `shiftboss.toml` 时由甲方生成：配置项见 `shiftboss.config`，取值从项目 README 提取，提取不到的问用户。
-/

/-! @original 3.0.8

8. 自动行为统一登记在 `shiftboss.config.AUTOMATION`，受 `shiftboss.toml` `[automation]` 开关控制并在简报标注（如【常驻验证：开】），关即不做。

-/

/-! @original 3.1

### 3.1 流程

-/

/-! @original 3.1.1

1. 开工与换会话接手先跑 `shiftboss inbox status` 与 `shiftboss recover --check`。
-/

/-! @original 3.1.2

2. 写任务书，提交并推送。**例外**：shiftboss 自身由甲方直接修改。
-/

/-! @original 3.1.3

3. 甲方自己运行 `shiftboss dispatch`；目标副本须空闲。乙方命令行由插件解析，判断「没装」前先查插件。
-/

/-! @clause 3.1.3
PARTIAL / INTEGRATED — 正常派发须由当前甲方发起且有可用副本。插件解析留在工具中。
-/

/-! @original 3.1.4

4. 各线状态只以收件箱为准，不看进程与会话记录。
-/

/-! @original 3.1.5

5. 验收按 [DONE.md](DONE.md) 第 3 节并严守 2.1 第 5 条：核对已有结果、日志与提交对应关系，仅在立即可完成时补一个定向检查；明确失败或证据缺失直接退回，不以转后台冒充通过。
-/

/-! @original 3.1.6

6. 交代经 `dispatch` 写入轮次记录，只写本轮独有信息与实测数字，不带入核对中读到的实现细节；含反引号、反斜杠、`<>`、`$` 的经 `-F` 传入。
-/

/-! @original 3.1.7

7. 交代列出本轮能做的全部事项；要甲方裁定的写明，并让乙方跳过该项继续。
-/

/-! @original 3.1.8

8. 任务书引用的数字当场重算，复算命令一并写入，并注明对不上以乙方查到的为准。
-/

/-! @original 3.1.9

9. 乙方执行中不追加交代（留待下轮）；严重影响本轮须先 `--close` 再重开或 `--fresh`。`--recover` 仅用于意外中断或超时挂死；`--close` 前检查工作树，有未提交改动不关（**例外**：超 1 小时无文件变动按卡死处理，`--close` 后不加 `--fresh` 续派收拾改动）。派活起不来时，修自身参数问题；属乙方外部故障的稍后重派。反复失败登记 `shiftboss puzzle`（附复现命令、报错首行与 `--line`），响铃试一次，解决后 `--resolve`。
-/

/-! @clause 3.1.9
PARTIAL / INTEGRATED — 意外中断与续派用不同动作表示。未提交文件、工作副本时限、
并发恢复去重和疑难登记的细节待建模。
-/

/-! @original 3.1.10

10. 合并后即推送；关会话与归档按 2.4。本地有合并提交时同步远端用 `git pull --no-rebase`。
-/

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

/-! @original 3.2

### 3.2 甲方另须决定

-/

/-! @original 3.2.1

1. 乙方按 `EXECUTORS.md` 第 1 节选；配额只是上限，不因空位强行加任务或拆细。
-/

/-! @original 3.2.2

2. 核对参考 `EXECUTORS.md` 第 2 节已知风险，仍守 2.1 第 5 条快速检查边界；该表更新由用户决定。
-/

/-! @original 3.2.3

3. 模型由用户指定；推理强度由甲方按表现在表头调整（`low/medium/high/xhigh`，禁用触发 plan 模式的 `max/ultra`），未填沿用默认。
-/

/-! @original 3.2.4

4. 改已发布数据的形状时，范围包括消费端；旧断言只许收窄。
-/

/-! @original 3.2.5

5. 目标独立、接口稳定才并行，共享底座变动先串行。
   **全局写权规则**：业务代码向所有乙方开放（不划独占目录，后提交方合 `main` 解冲突）；检查代码（脚本、测试、基线）须由 `main` 上任务书表头「改检查：是」授权（新增测试另须用户同意）。
-/

/-! @clause 3.2.5
PARTIAL / INTEGRATED — 写权由 CanWriteCode 表达，旧路径提示不构成权限条件。
协作成本与测试审批的完整语义待建模。
-/

/-! @original 3.2.6

6. 任务先后写进表头「派发前置 / 合入前置」（前置归档才满足，未满足入口拒执行）。默认仅设合入前置；仅当一线产出作本线输入数据时才设派发前置。
-/

/-! @clause 3.2.6
PARTIAL / INTEGRATED — 派发与合入前置任务须已归档；两类前置分别表示。
-/
def rule_3_2_6_dispatch (s : State) (t : TaskId) : Prop :=
  ∀ p, s.dispatchDep t p → (s.task p).phase = .archived

def rule_3_2_6_merge (s : State) (t : TaskId) : Prop :=
  ∀ p, s.mergeDep t p → (s.task p).phase = .archived

/-! @original 3.2.7

7. 派活时判定表头「破坏性」：会使既有能力不可用的写 `是` 并在合同列出允许失去的能力，其余写 `否`。写权按 3.2 第 5 条执行。
-/

/-! @original 3.2.8

8. 合同的禁令只写用户或架构定过的事，不自造一刀切的禁令。

-/

/-! @original 3.2.9

9. 任务书按表头 `类别` 排优先次序；冲突或资源紧缺时次序在前的先做，甲方按此自行调度，不逐次报告用户：

   | 类别 | 次序 | 派发条件 | 资源紧缺或冲突时 | 结果的有效性 |
   | --- | --- | --- | --- | --- |
   | 架构 | 1 | 随时 | 先占副本与额度 | 有效 |
   | 开发 | 2 | 随时 | 让架构 | 有效 |
   | 修复 | 3 | 随时 | 按被挡住者的类别排；挡住常驻验证生成的按架构排 | 有效 |
   | 核对 | 4 | 随时 | 让前三类 | 清单以交回时的 main 为准 |
   | 性能 | 5 | 随时，同时只开一条 | 最先让出 | 按巡检最高耗时目标查源码，仅修确认不合理写法，否则记依据收尾 |
   | 默认 | — | 未填按开发 | — | — |

-/

/-! @original 3.2.10

10. 并发以实际合入效率为准：顺畅串行线不打断拆分，并行造成频繁冲突/等待时收拢后续派发。
-/

/-! @original 3.2.11

11. 新接入的乙方先派一份 `onboard` 任务书；按 `taskbook new` 回显的参考答案逐题批改，批改结果报用户，作为更新 `EXECUTORS.md` 的依据。
12. **草案共审（`--kind rfc`）**：有盲区或不确定性的方案，由甲方与独立乙方经文件中转对抗评审：
    - **分工**：甲方维护 `draft.md` 与 `rounds.md`，乙方只读源码/草案、仅写 `delivery.md`（按 `F1/F2/...` 标级别、源码依据与修改建议），复用会话多轮收敛；
    - **两阶段**：阶段一（通常 2–4 轮）清零致命/边界漏洞，客观定不了的剥离「待用户决断」；阶段二补齐精简 `proof.lean`（仅证核心不变量，可引 Mathlib、次要引理可省略，不跑实机 Lean 编译）并由乙方联合终审；
    - **定稿冻结**：终审通过且用户拍板后，将 `draft.md`（升格 `spec.md`）与 `proof.lean` 移入 `doc/rfc/<NNN>-<slug>/` 并 `--done` 归档；**已审定稿文档冻结禁止原地追加**，延伸或修订须另建 `<NNN>.1-<slug>/` 或新序号目录独立存放。

-/

/-! @original 3.3

### 3.3 合并

-/

/-! @original 3.3.1

1. 合并冲突按 2.3 撤回并打回原线。
-/

/-! @original 3.3.2

2. 合并后即推送，耗时核对放推送之后；改检查代码的线核对未放宽断言后以 `--checks-reviewed` 合入；同改生成器与读取方的线先合生成器提交，待常驻验证发布后再合分支 tip。
-/

/-! @clause 3.3.2
PARTIAL / INTEGRATED — 快速检查、检查改动的授权和人工核对、生产者与读取方发布前置。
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

3. 交回报了文档冲突时，合并后按 [OPERATIONS.md](OPERATIONS.md) 第 7 节重写所列文档，冲突处改从架构依据；不阻塞派活。
-/

/-! @original 3.3.4

4. 项目在 `shiftboss.toml` `[automerge] subtypes` 登记的子类型，满足条件时由常驻验证合并推送并保留任务书；甲方复核后 `shiftboss automerge --ack` 关会话归档推送（失败不记复核）。
-/

/-! @clause 3.3.4 | 4. 项目在 `shiftboss.toml`
PARTIAL / INTEGRATED — 已登记子类型和自动资格作为独立配置与交回证据输入。
自动合入复用必要的合入条件，不需要代理会话授权，也不允许改检查。
成功后的待复核状态由甲方 ack 关闭。外部提交、归档与推送失败尚未展开。
-/
def AutoConfigured (s : State) (t : TaskId) : Prop :=
  s.autoConfigured t ∧ s.autoEligible t ∧ ¬ s.modifiesChecks t

/-! @original 3.3.5

5. 核对不过直接打回，不代补救：记退回与差错，交代仅写「哪里不成立＋判据」；先查口径是否被绕开，再看数字。
-/

/-! @original 3.3.6

6. 新增测试须用户同意（按 2.1 第 7 条登记），甲方核对其必要性（守何规则、为何既有检查覆盖不到、删去何项）；反证（改回原样应失败）由乙方脚本或核对线执行，甲方只核回显。
-/

/-! @original 3.3.7

7. 日志只抽查关键结论、失败项与对应提交，不符按第 5 条打回。依赖前一步的合并/派活/归档须确认退出 0；预期须出自独立规范，动态计数取机读原件；Git 祖先判定区分 0/1 与对象缺失（缺对象先 fetch）；同工作树台账操作由工作树锁串行。
-/

/-! @original 3.3.8

8. 进展合并按核对过的提交号合并，不按分支最新位置。
-/

/-! @original 3.3.9

9. 验收差错（含甲方）记入 `mistakes.md`；固化进权威文档或自动检查后归档至 `mistakes-archive/`（命令见 [OPERATIONS.md](OPERATIONS.md)）。
-/

/-! @original 3.3.10

10. 核对规则落实情况先确认规则的计量口径；迁移类除数值不变外抽查来源与名字语义相符。
-/

/-! @original 3.3.11

11. 每清零一类违规，提议一道可独立运行的守卫检查；经用户同意后登记至快检或推送守卫，不自动加。
-/

/-! @original 3.3.12

12. 修回归以引入它的提交为单位排查全部改动处。
-/

/-! @original 3.3.13

13. 清单类交回按领域分表，甲方仅快速抽查；全量复核与漏项定位交脚本或独立核对线，确认后开修复线并将盲区写入下轮合同。
-/

/-! @original 3.3.14

14. 「破坏性：否」的线快速抽查「受影响的既有能力」证据，对不上按第 5 条打回。
-/

/-! @original 3.3.15

15. 打回前在项目说明与核心代码里查证判据，不凭「写法像违规」下结论。
-/

/-! @original 3.3.16

16. 乙方「做完了没推」时先读其副本里的交回再续派，不只催推送。
-/

/-! @original 3.3.17

17. 修用户报错以复现路径经过原始调用栈帧为准；主判据成立且追加样本无失败即明示未验边界收尾。
-/

/-! @original 3.3.18

18. 全量验证闸失明（大面积回归未修）期间，不合入大范围重构。
-/

/-! @clause 3.3.18 | 18. 全量验证闸失明
PARTIAL / INTEGRATED — 全量验证失明时不得合入大范围重构。
-/
def rule_3_3_18 (s : State) (t : TaskId) : Prop :=
  ¬ (s.blind = true ∧ (s.task t).largeUi = true)

/-! @original 3.3.19

19. 判「待发布后补」或发布滞后前，先看最近一轮生成是否在该提交上完成；未完成即按生成失败处理。

-/

/-! @original 3.3b

### 3.3b 常驻验证

-/

/-! @original 3.3b.1

1. 停用期间的报告只作历史结果。
-/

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

/-! @original 3.3b.4

4. 派生物是否已发布看报告的 `publication`，不看是否全绿。
-/

/-! @clause 3.3b.4
PARTIAL / INTEGRATED — 发布与普通验证红为独立状态维度。实际报告和生成源身份待建模。
-/

/-! @original 3.3b.5

5. 超时预算的红归测试与构建线（仅无其他在办线时派活，其余时间认领挂起）；开发线不各自跑例行构建，仅判据需要时自行构建。
-/

/-! @original 3.3b.6

6. 生成红挡住整轮验证时，甲方停下引入它的线的当前一段，令其先修再继续。
-/

/-! @original 3.3b.7

7. 改了 `verify.py` 须重起常驻验证：`shiftboss verify stop` 后 `shiftboss verify start --publish`。
-/

/-! @original 3.3b.8

8. 修了验证器自身而主线没有新提交时，用 `shiftboss verify rerun` 让它重验已验过的提交（先停、后起）。
-/

/-! @original 3.3b.9

9. 开修复线前读失败日志：多项失败逐项归类，各类分开开线；任务书列出全部失败项。
-/

/-! @original 3.3b.10

10. 验证成批报红不二分，报告附改过日志路径的候选提交（未命中则列整批）；甲方据此开 `sweep` 定位或直接开修复线。

-/

/-! @original 3.3c

### 3.3c 检查的两类

| 类 | 特征 | 在哪跑 |
| --- | --- | --- |
| 快速检查 | 秒级；规则简单；只读源码，不依赖派生物与浏览器；能单独运行 | 提交钩子和合入时执行；可用 `shiftboss check` 定位；报违规即拒收 |
| 全量核对 | 耗时；全量；依赖派生物、构建或浏览器；要求精确定位 | 常驻验证或低频的核对线（任务书子类型 `sweep`）；报红进收件箱，按 3.3b |

项目快检命令统一登记在 `[merge] fast_commands`，任务书「快速检查」仅引用所需名称，命中本次改动 `when` 才执行；共同结构守卫不可关闭，后台全量检查不受任务选择影响（细节见 [OPERATIONS.md](OPERATIONS.md)）。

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

1. 新增或跨类迁移检查须用户同意（3.3 第 11 条）。**例外**：快检单项实测超 60 秒直接挪入常驻验证。
-/

/-! @original 3.3c.2

2. 检查的 `when` 覆盖它实际扫描的全部目录；只改未覆盖目录的合并不触发它，违规会漏进 main。

-/

/-! @original 3.4

### 3.4 拆分

-/

/-! @original 3.4.1

1. 每份任务书须可独立验收；拆分用于缩小阻塞或分离独立成果（不等于并行，有依赖可串行）。
-/

/-! @original 3.4.2

2. 表头「预计要动哪儿」是提示，不是限制。
-/

/-! @original 3.4.3

3. 旧任务书理清的代价高过重写时就归档，余下的写成新任务书；归档写清状态格的依据，不伪造交回。
-/

/-! @original 3.4.4

4. 进度指标须写明是哪几个数，并指向结构性判据。
-/

/-! @original 3.4.5

5. 修复常驻验证报出的红一律新开会话（`--fresh`）。
-/

/-! @original 3.4.6

6. 乙方推不动时先查方向、判据与阻塞，按 2.4 重定目标或拆分，不靠堆会话/并发解决方向问题。

-/

/-! @original 3.5

### 3.5 待议

能定的直接写入合同，需用户拍板的按 2.1 第 7 条登记。

转入 `待议` / `待定夺` 且本轮不续派的任务，必须立即 `shiftboss dispatch <名> --close` 释放副本与配额（保留会话历史）。

留守在办的 `待议` / `待定夺` 任务须绑定至少一个唤醒源（`ask`/`need`/`puzzle`、未满足 `派发前置` 或 `--line` 关联 `todo`），并在简报独立 `【待议】` 段落显式列出（涉用户决策的须同时 `shiftboss ask`）；既无用户裁定又无未来唤醒源的，不得长期挂起，当场按当前边界归档（后续有新证据另开线并指回 `来源`）。

-/

/-! @clause 3.5
PARTIAL / INTEGRATED — 转入待议/阻塞态且本轮不立即续派时，须关闭空转会话并绑定结构化唤醒源
（未决用户裁定依赖、未满足的派发前置或关联待办）；无唤醒源时不得挂起待议，须在当前边界归档。
省略具体命令行参数及归档文本格式。
-/
def HasWakeupSource (s : State) (t : TaskId) : Prop :=
  (∃ i d, s.outstanding t i ∧ s.dependsOnAnswer t i d ∧ s.answer d = .pending) ∨
  (∃ p, s.dispatchDep t p ∧ (s.task p).phase ≠ .archived) ∨
  s.todoWakeup t

def ParkedNoOpenSession (s : State) : Prop :=
  ∀ t, s.known t → (s.task t).parked = true →
    (s.task t).phase = .queued ∧ (s.task t).sessionOpen = false ∧ (s.task t).process = .inactive

/-! @original 3.6

### 3.6 推进

-/

/-! @original 3.6.1

1. 任务书链自行推进；交付模式、线的定位与 shiftboss 的问题由甲方直接定、直接改，写明理由。
-/

/-! @original 3.6.2

2. 需求是否成立或引入新能力类别需用户定夺时按 2.1 第 7 条登记，其余继续。
-/

/-! @original 3.6.3

3. 把要求归给用户前，沿来源链查用户原话；查不到的写成「甲方定」，向用户提起时说明是推断。
-/

/-! @original 3.6.4

4. 登记选择或设计确认前，对照用户最近定的原则；已有答案的直接执行，不重复请求确认。
-/

/-! @original 3.6.5

5. 原话有歧义且影响取舍时，一句话写清理解与待定点并按 2.1 第 7 条登记，可独立推进部分照常派发。
-/

/-! @original 3.6.6

6. 用户报错缺步骤先查上下文与日志，仍缺记「待你补充」；修复按现象类定范围，其余可做部分继续。

-/

/-! @original 3.7

### 3.7 待办与空闲工作

-/

/-! @original 3.7.1

1. 门铃是唤醒通知，处理范围以当前收件箱、简报、用户已授权的持续事项及自动开关为准；部分乙方在跑不免除甲方处理其余可办事项。
-/

/-! @original 3.7.2

2. 触发后的动作按下表执行，无须用户再次催办或重复授权。

| 对象 | 触发后的处理 |
| --- | --- |
| 条件已满足的待办 | 当轮按正文推进；办妥或转入明确任务书/新触发待办后关闭。 |
| 空闲全项目审查 | `idle_audit` 开启、连续两次空闲且 `main` 已前进时，当轮建审查线、提交推送并派出。 |
| 已授权持续性能排查 | 沿巡检最高耗时目标查源码；写法合理记依据结束，不合理才开修复，不连开测量线。 |
| 旧提醒 / 重复通知 | 核对台账已办妥且无增量则跳过，继续本轮其他可办事项。 |
| 默认 | 授权与开关范围内按类别次序推进；需新授权/取舍登记待定，其余照常。 |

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

/-! @original 3.7.4

4. 办完上述事项即按 3.0 第 2 条退出判据结束回复。

-/

/-! @original 3.8

### 3.8 断电／崩溃

甲方恢复会话时由生命周期钩子运行 `recover` 接回意外中断会话，再按 3.0 核对设施（细节见 [RECOVERY.md](RECOVERY.md)）；恢复成功不等于验收通过。

-/

/-! @clause 3.8
PARTIAL / INTEGRATED — 原线中断后恢复保留任务身份、合同核对与轮次。
具体会话令牌、恢复的宿主协议及文件系统状态待建模。
-/

/-! @original 4

## 4. 乙方

-/

/-! @original 4.1

### 4.1 流程

-/

/-! @original 4.1.1

1. `git fetch origin`；任务书以 `origin/main` 上的为准。
-/

/-! @original 4.1.2

2. 从 `origin/main` 的 `meta.json` 取「你的工作副本」与「分支」；仅当前目录不符才停下。
-/

/-! @clause 4.1.2
PARTIAL / INTEGRATED — 乙方任务操作要求匹配副本。分支切换规则尚未建模。
-/

/-! @original 4.1.3

3. 切到该分支（远端没有就从 `origin/main` 建），合入 `origin/main`；`dispatch` 回显已切好并合过的跳过。
-/

/-! @original 4.1.4

4. 读 `contract.md` 与 `rounds.md`；`rounds.md` 末条为本轮交代。
-/

/-! @original 4.1.5

5. 按 `meta.json` 的 `完成标准` 查 [DONE.md](DONE.md) 第 2 节同名列：只做「必须」「是」的动作。
-/

/-! @original 4.1.6

6. 按合同做到要求形态为止，扩展建议写进交回（生命周期按 2.4）。「破坏性：否」不得减少既有能力（做不到标待议）；「破坏性：是」仅可失去合同所列能力并逐条报告。
-/

/-! @original 4.1.7

7. 测试与构建线新增常驻测试在同一段内登记到 `shiftboss.toml` `[regen] plan` 的对应 gate。
-/

/-! @original 4.1.8

8. 交回前再 `git fetch origin` 并合入 `origin/main`，解决冲突；合入触及本线判据的，在合入后的代码上重跑。
-/

/-! @original 4.1.9

9. 交回回显须出自最终代码并覆盖全部所述项，临时脚本与回显留证据目录供复现。
-/

/-! @original 4.1.10

10. 写 `delivery.md`（顶部写执行状态），经提交钩子过快检后推送（无钩子跑 `shiftboss check`）；与 `main` 冲突会被 hub 拒收（`停下` 除外）。推送回显有认领红则下段先修。
-/

/-! @clause 4.1.10
PARTIAL / INTEGRATED — 交回需乙方写权及快速检查通过。Git 冲突和拒收的例外尚未建模。
-/

/-! @original 4.1.11

11. 引用的任务书用 `shiftboss taskbook show <名字>` 读，在办与已归档都可找到。

-/

/-! @original 4.2

### 4.2 卡住

-/

/-! @original 4.2.1

1. 做不到的不绕过：交回写明卡点并标待议，其余条目照常完成。
-/

/-! @original 4.2.2

2. 卡点报告立即推送。
-/

/-! @original 4.2.3

3. 禁令与正确结果冲突时标待议。

-/

/-! @original 4.3

### 4.3 写权

-/

/-! @original 4.3.1

1. 只写 `delivery.md`；`contract.md` 中只可改各条状态行的状态词。
-/

/-! @clause 4.3.1
PARTIAL / INTEGRATED — 任务书乙方写权复用 CanWriteTaskbook。
-/

/-! @original 4.3.2

2. 权威数据源与消费端不符时，以项目架构依据指定的单一事实源为准。
-/

/-! @original 4.3.3

3. 写权按 3.2 第 5 条执行：必要业务实现与调用方直接改，交回简述范围；检查代码须先经「改检查：是」授权。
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

5. 不跑派生物生成、不提交派生物（仅常驻验证发布，项目文档另有许可除外）；同改 `[merge] producer_paths` 与读取方时，生成器单独提交并在交回写明提交号（产物不变附证据以 `--outputs-unchanged` 合入）。
-/

/-! @clause 4.3.5
PARTIAL / INTEGRATED — 读取端发布约束复用 3.3.2；生成权限及不变产物例外待建模。
-/

/-! @original 4.3.6

6. 临时证据放副本 `out/<任务书名>/`，跨线复核原件放家目录 `out/tasks/<任务书名>/`（交回标明提交、复现命令与路径），归档统一清理；长期脚本按项目目录正常提交。
-/

/-! @original 4.3.7

7. 项目说明登记的共用验证现场按项目缓存位置取用，不放 `out/`，不随归档删除。
-/

/-! @original 4.3.8

8. 「关联在办线」可只读查进度，但不改本线范围、不依赖其未合入改动，需协调处写进交回。
-/

/-! @original 4.3.9

9. 大 JSON 用 `shiftboss inspect` 按字段查询，省略预览不得作完整证据；事件按同调用身份配对，缺终态保持未知，命令退出前不判通过（参数见 [OPERATIONS.md](OPERATIONS.md)）。

-/

/-! @original 5

## 5. 通用

-/

/-! @original 5.1

1. 判据须能区分做成与没做成；新检查须反证：改回原样应失败。
-/

/-! @original 5.2

2. 范围按需改动的文件倒推，含消费端。
-/

/-! @original 5.3

3. 继承的前提须重新核实。
-/

/-! @original 5.4

4. 复核走另一条独立路径。

-/

/-! @original 5.1

### 5.1 工具化与文档化

甲方将重复机械操作沉淀为脚本、将稳定规则写入项目权威文档供任务书引用，不向乙方转嫁例行台账或长报告任务；乙方专注代码实现、规定检查与简短交回。
- 稳定规则写项目权威文档（不混入通用 ShiftBoss 规范）；可机判核对走现成检查（按 3.3c 登记）；一次性取证按 4.3 第 6 条存 `out/` 随归档清理。

-/

/-! @original 5.1.1

1. 判据须指向现成规则、执行入口与预期结果。
-/

/-! @original 5.1.2

2. 同源同结果直接复用，仅相关输入、实现或证据变化时重核。
-/

/-! @original 5.1.3

3. 文档说明、检查接线与业务通过分别报告，不互相替代。

-/

/-! @original 5.2

### 5.2 轻量协作与交付推进

-/

/-! @original 5.2.1

1. 文件变动与提交关系直接使用 Git（`git status` / `git diff`）跟踪，不另建逐文件身份或写权台账。
-/

/-! @original 5.2.2

2. 未经用户明确要求，禁止以计算/校验文件 SHA 作为派发、审阅、合并或归档条件。
-/

/-! @original 5.2.3

3. 交回简述实际代码改动、检查结果与确切未完项，不为报告新增脚本。
-/

/-! @original 5.2.4

4. 简报「交付推进」统计自最近源码合入后的连续仅报告交回（默认 5 次告警，源码合入即清零；未提交代码不当已集成成果）。

-/

/-! # 组合语义

除下列显式转换外，不假定任何动作合法。环境输入不等价于 Agent 权限。
TaskId 是任意自然数，不限制系统任务数。任务可新增，依赖关系为固定输入。
删除任务、改依赖、真实 Git 事务及完整会话生命周期尚未建模。
sessionExit 表示甲方会话退出；乙方意外中断与用户取消单独建模。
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

def CanPark (s : State) (a : SessionId) (t : TaskId) : Prop :=
  s.known t ∧ rule_3_0_1 s a ∧ (s.task t).phase = .returned ∧
  (s.task t).hasUnmerged = false ∧ (s.task t).awaitingAck = false ∧
  HasWakeupSource s t

def CanDeliver (s : State) (a : SessionId) (t : TaskId) (d : Delivery) : Prop :=
  s.known t ∧ CanWriteTaskbook s a t .delivery ∧ (s.task t).phase = .running ∧
  QuickPassed s t ∧ (d = .stopped → CanStop s t)

def merged (s : State) (t : TaskId) (automatic : Bool) : State :=
  updateTask s t { s.task t with
    hasUnmerged := false, integrated := true, awaitingAck := automatic }

def archived (s : State) (t : TaskId) (archivedAt : Nat) : State :=
  let closed := updateTask s t { s.task t with
    phase := .archived, sessionOpen := false, process := .inactive, awaitingAck := false, parked := false }
  match (s.task t).repair, (s.task t).integrated with
  | some revision, true => { closed with failures := retireFailure s.failures t revision archivedAt }
  | _, _ => closed

@[simp] theorem archived_authority (s : State) (t : TaskId) (archivedAt : Nat) :
    (archived s t archivedAt).authority = s.authority := by
  simp only [archived]
  split <;> rfl

@[simp] theorem archived_task (s : State) (t : TaskId) (archivedAt : Nat) :
    (archived s t archivedAt).task t =
      { s.task t with phase := .archived, sessionOpen := false, process := .inactive, awaitingAck := false, parked := false } := by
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
  | park (a : SessionId) (t : TaskId)
  | unpark (a : SessionId) (t : TaskId)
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
          phase := .running, sessionOpen := true, process := .running, parked := false,
          rounds := (s.task t).rounds + 1 })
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
  | park (s : State) (a : SessionId) (t : TaskId) (h : CanPark s a t) :
      Step s (.park a t) (updateTask s t
        { s.task t with phase := .queued, parked := true, sessionOpen := false, process := .inactive })
  | unpark (s : State) (a : SessionId) (t : TaskId)
      (hk : s.known t) (ha : rule_3_0_1 s a) (hp : (s.task t).parked = true) :
      Step s (.unpark a t) (updateTask s t { s.task t with parked := false })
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
  | park => exact hu
  | unpark => exact hu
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
    exact ⟨rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl⟩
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
  | .finishItem _ k _ | .mergeProducer _ k | .requeue _ k | .park _ k | .unpark _ k | .autoMerge k | .ackAutoMerge _ k _ => k = t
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
  | park a k permission =>
    apply update
    intro equal
    subst k
    cases closed.symm.trans permission.2.2.1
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
  | park _ _ permission => cases permission.2.2.1
  | unpark _ _ _ _ parked => cases parked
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
    exact ⟨fun _ _ => ⟨rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl⟩, fun _ h => h, fun _ => rfl⟩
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

/-- 自动合入后任务进入待复核态：普通归档与重排均被阻止，须由当值甲方 ack 归档。 -/
theorem auto_merged_requires_ack {s next after : State} {a : SessionId} {t : TaskId}
    {archivedAt : Nat} (auto : Step s (.autoMerge t) next) :
    (next.task t).awaitingAck = true ∧
    (¬ Step next (.archive a t archivedAt) after) ∧
    (¬ Step next (.requeue a t) after) := by
  cases auto
  refine ⟨by simp [merged], ?_, ?_⟩
  · intro plainArchive
    cases plainArchive with
    | archive _ _ _ _ notAwaiting _ =>
      simp [merged] at notAwaiting
  · intro plainRequeue
    cases plainRequeue with
    | requeue _ _ _ _ _ _ _ notAwaiting =>
      simp [merged] at notAwaiting

/-- 对某一具体动作的弱公平：若从某时刻起该动作持续可执行，则它最终会发生。
    公平性只施加于工作流履约动作，不施加于 `sessionExit`、`withdraw` 等环境扰动，
    以免强制环境破坏而与稳定性前提矛盾。 -/
def WeaklyFairAction (state : Nat → State) (event : Nat → Event) (action : Event) : Prop :=
  ∀ start,
    (∀ n, start ≤ n → ∃ next, Step (state n) action next) →
    ∃ n, start ≤ n ∧ event n = action

/-- 对某一类动作（如任意当值会话关闭同一任务的补核）的弱公平：
    若从某时刻起每步都存在该类可执行动作，则该类动作最终会发生。 -/
def WeaklyFairClass (state : Nat → State) (event : Nat → Event) (P : Event → Prop) : Prop :=
  ∀ start,
    (∀ n, start ≤ n → ∃ e next, P e ∧ Step (state n) e next) →
    ∃ n, start ≤ n ∧ P (event n)

def CloseFollowupEvent (t : TaskId) (e : Event) : Prop :=
  ∃ a, e = .closeFollowup a t

theorem fair_followup_resolution (state : Nat → State) (event : Nat → Event)
    (start : Nat) (t : TaskId) (a : SessionId)
    (steps : ∀ n, Step (state n) (event n) (state (n + 1)))
    (fair : WeaklyFairAction state event (.closeFollowup a t))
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
  obtain ⟨n, _, scheduled⟩ := fair start (by
    intro n lower
    obtain ⟨known, authorized, received, checked⟩ := requirements n lower
    exact ⟨_, Step.closeFollowup (state n) a t known authorized (alwaysPending n lower) received checked⟩)
  have closes := steps n
  rw [scheduled] at closes
  exact never ⟨n + 1, by omega, close_step_resolves_followup closes⟩

/-- 活性前提可满足性见证：存在同时满足 `WeaklyFairAction` 与 `WeaklyFairClass`
    及持续前置的合法可达轨迹，避免活性定理成为真空真理。 -/
theorem fair_followup_witness_exists :
    ∃ (state : Nat → State) (event : Nat → Event),
      Reachable (state 0) ∧
      (∀ n, Step (state n) (event n) (state (n + 1))) ∧
      PendingFollowup (state 0) 0 ∧
      WeaklyFairAction state event (.closeFollowup 0 0) ∧
      WeaklyFairClass state event (CloseFollowupEvent 0) ∧
      (∀ n, (state n).known 0 ∧ DispatcherOnDuty (state n) 0 ∧
        FollowupInputsReady (state n) 0 ∧ (state n).followupChecked 0) := by
  obtain ⟨s, reached, pending, known, _, appointed, published, checked⟩ :=
    followup_without_owner_reachable
  let active := transferAuthority s 0
  let closed := updateTask active 0 { active.task 0 with followup := false }
  let trace : Nat → State := fun n => match n with | 0 => active | _ + 1 => closed
  let act : Nat → Event := fun n => match n with | 0 => .closeFollowup 0 0 | _ + 1 => .userPrompt 0
  have hClose : Step active (.closeFollowup 0 0) closed :=
    Step.closeFollowup active 0 0 known ⟨appointed, rfl⟩ pending published checked
  have hLoop : Step closed (.userPrompt 0) closed := by
    have same : transferAuthority closed 0 = closed := rfl
    exact same ▸ Step.userPrompt closed 0 appointed
  refine ⟨trace, act, .next reached (.userPrompt s 0 appointed), ?_, pending, ?_, ?_, ?_⟩
  · intro n
    cases n with
    | zero => exact hClose
    | succ _ => exact hLoop
  · intro start enabled
    cases start with
    | zero => exact ⟨0, Nat.le_refl 0, rfl⟩
    | succ k =>
      obtain ⟨_, step⟩ := enabled (k + 1) (Nat.le_refl _)
      cases step with
      | closeFollowup _ _ _ _ registered _ _ =>
        simp [trace, closed] at registered
  · intro start enabled
    cases start with
    | zero => exact ⟨0, Nat.le_refl 0, ⟨0, rfl⟩⟩
    | succ k =>
      obtain ⟨e, _, ⟨a, rfl⟩, step⟩ := enabled (k + 1) (Nat.le_refl _)
      cases step with
      | closeFollowup _ _ _ _ registered _ _ =>
        simp [trace, closed] at registered
  · intro n
    cases n with
    | zero => exact ⟨known, ⟨appointed, rfl⟩, published, checked⟩
    | succ _ => exact ⟨known, ⟨appointed, rfl⟩, published, checked⟩

/-- 候选活性（交接 + 固定会话级弱公平）：当值会话允许交接，
    每个固定会话的关闭事件各自满足弱公平，是否足以保证补核关闭。 -/
def Goal_fair_followup_across_handoffs : Prop :=
  ∀ (state : Nat → State) (event : Nat → Event) (start : Nat) (t : TaskId),
    (∀ a, WeaklyFairAction state event (.closeFollowup a t)) →
    Reachable (state start) → (∀ n, Step (state n) (event n) (state (n + 1))) →
    PendingFollowup (state start) t →
    (∀ n, start ≤ n → (state n).known t ∧ FollowupInputsReady (state n) t ∧
      (state n).followupChecked t ∧ ∃ a, DispatcherOnDuty (state n) a) →
    ∃ finish, start < finish ∧ ¬ PendingFollowup (state finish) t

def handoffInitial : State :=
  { followupInitial with dispatcher := fun a => a = 0 ∨ a = 1 }

/-- 两位甲方之间持续交接时，对任一固定会话而言 `.closeFollowup a t` 都不持续可执行，
    因此仅靠固定会话级弱公平无法保证补核关闭。 -/
theorem handoff_event_fairness_insufficient : ¬ Goal_fair_followup_across_handoffs := by
  intro goal
  let active := transferAuthority handoffInitial 0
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
  let s0 := transferAuthority published 0
  let s1 := transferAuthority published 1
  have hInitial : Initial handoffInitial :=
    ⟨fun _ _ => ⟨rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl, rfl⟩, fun _ h => h, fun _ => rfl⟩
  have hDisp0 : handoffInitial.dispatcher 0 := Or.inl rfl
  have hDisp1 : handoffInitial.dispatcher 1 := Or.inr rfl
  have hActive : Reachable active := .next (.initial _ hInitial) (.userPrompt _ _ hDisp0)
  have hDispatch : CanDispatch active 0 0 :=
    ⟨rfl, ⟨hDisp0, rfl⟩, rfl, by change 0 < 20; decide, fun _ h => False.elim h,
      fun _ h => False.elim h, trivial, ⟨[], rfl, by simp⟩, 1, rfl, trivial⟩
  have hRunning : Reachable running := .next hActive (.dispatch active 0 0 hDispatch)
  have hDelivery : CanDeliver running 1 0 .done :=
    ⟨rfl, ⟨rfl, trivial, rfl, rfl⟩, rfl, fun _ _ => trivial, fun h => by cases h⟩
  have hReturned : Reachable returned := .next hRunning (.deliver running 1 0 .done hDelivery)
  have visible : rule_3_3_18 returned 0 := by
    rintro ⟨blind, _⟩
    cases blind
  have hMerge : CanMerge returned 0 0 := by
    refine ⟨⟨hDisp0, rfl⟩, ⟨rfl, by change Phase.returned ≠ .archived; decide, rfl,
      fun _ h => False.elim h, visible, fun _ _ => trivial, fun h => False.elim h⟩, ?_⟩
    intro impossible
    cases impossible
  have hIntegrated : Reachable integrated := .next hReturned (.merge returned 0 0 hMerge)
  have hReviewed : Reachable reviewed :=
    .next hIntegrated (.review integrated 0 0 .publicationOnly rfl ⟨hDisp0, rfl⟩ rfl)
  have hArchive : CanArchive reviewed 0 0 :=
    ⟨rfl, ⟨hDisp0, rfl⟩, ⟨rfl, Or.inr (Or.inr (Or.inl ⟨rfl, rfl⟩))⟩, fun h => by cases h⟩
  have hClosed : Reachable closed := .next hReviewed (.archive reviewed 0 0 0 hArchive rfl (by decide))
  have hRegistered : Reachable registered :=
    .next hClosed (.registerFollowup closed 0 0 rfl ⟨hDisp0, rfl⟩ ⟨rfl, 0, rfl⟩ rfl)
  have hPublished : Reachable published := .next hRegistered (.publish registered 0 rfl)
  have hS0 : Reachable s0 := .next hPublished (.userPrompt published 0 hDisp0)
  let trace : Nat → State := fun n => if n % 2 = 0 then s0 else s1
  let act : Nat → Event := fun n => if n % 2 = 0 then .userPrompt 1 else .userPrompt 0
  have hSteps : ∀ n, Step (trace n) (act n) (trace (n + 1)) := by
    intro n
    by_cases even : n % 2 = 0
    · have odd : (n + 1) % 2 ≠ 0 := by omega
      simp only [trace, act, even, odd, ↓reduceIte]
      have eq1 : transferAuthority s0 1 = s1 := rfl
      exact eq1 ▸ Step.userPrompt s0 1 hDisp1
    · have evenNext : (n + 1) % 2 = 0 := by omega
      simp only [trace, act, even, evenNext, ↓reduceIte]
      have eq0 : transferAuthority s1 0 = s0 := rfl
      exact eq0 ▸ Step.userPrompt s1 0 hDisp0
  have hFair : ∀ a, WeaklyFairAction trace act (.closeFollowup a 0) := by
    intro a start enabled
    by_cases isZero : a = 0
    · subst isZero
      let m := if start % 2 = 0 then start + 1 else start
      have hmGe : start ≤ m := by dsimp [m]; split <;> omega
      have hmOdd : m % 2 ≠ 0 := by dsimp [m]; split <;> omega
      obtain ⟨_, step⟩ := enabled m hmGe
      simp only [trace, hmOdd, ↓reduceIte] at step
      cases step with
      | closeFollowup _ _ _ auth _ _ _ =>
        have zeroEqOne : (0 : Nat) = 1 := auth.2
        cases zeroEqOne
    · let m := if start % 2 = 0 then start else start + 1
      have hmGe : start ≤ m := by dsimp [m]; split <;> omega
      have hmEven : m % 2 = 0 := by dsimp [m]; split <;> omega
      obtain ⟨_, step⟩ := enabled m hmGe
      simp only [trace, hmEven, ↓reduceIte] at step
      cases step with
      | closeFollowup _ _ _ auth _ _ _ =>
        exact False.elim (isZero auth.2)
  have hReady : ∀ n, 0 ≤ n → (trace n).known 0 ∧ FollowupInputsReady (trace n) 0 ∧
      (trace n).followupChecked 0 ∧ ∃ a, DispatcherOnDuty (trace n) a := by
    intro n _
    have inputs0 : FollowupInputsReady s0 0 := by
      intro p target
      change p = 0 at target
      subst p
      rfl
    have inputs1 : FollowupInputsReady s1 0 := by
      intro p target
      change p = 0 at target
      subst p
      rfl
    by_cases even : n % 2 = 0
    · simp only [trace, even, ↓reduceIte]
      exact ⟨rfl, inputs0, trivial, 0, hDisp0, rfl⟩
    · simp only [trace, even, ↓reduceIte]
      exact ⟨rfl, inputs1, trivial, 1, hDisp1, rfl⟩
  obtain ⟨finish, _, done⟩ := goal trace act 0 0 hFair hS0 hSteps rfl hReady
  by_cases even : finish % 2 = 0
  · simp only [trace, even, ↓reduceIte] at done
    exact done rfl
  · simp only [trace, even, ↓reduceIte] at done
    exact done rfl

/-- 交接场景下的正结果：只要弱公平落在「由当前任意当值会话关闭该任务补核」
    这一动作类上，即使甲方会话频繁交接，补核仍必然最终关闭。 -/
theorem role_fair_followup_across_handoffs (state : Nat → State) (event : Nat → Event)
    (start : Nat) (t : TaskId)
    (steps : ∀ n, Step (state n) (event n) (state (n + 1)))
    (fair : WeaklyFairClass state event (CloseFollowupEvent t))
    (pending : PendingFollowup (state start) t)
    (requirements : ∀ n, start ≤ n → (state n).known t ∧ FollowupInputsReady (state n) t ∧
      (state n).followupChecked t ∧ ∃ a, DispatcherOnDuty (state n) a) :
    ∃ finish, start < finish ∧ ¬ PendingFollowup (state finish) t := by
  apply Classical.byContradiction
  intro never
  have alwaysPending : ∀ n, start ≤ n → PendingFollowup (state n) t := by
    intro n lower
    by_cases atStart : start = n
    · simpa [← atStart] using pending
    · exact Classical.byContradiction (fun notPending => never ⟨n, by omega, notPending⟩)
  obtain ⟨n, _, a, scheduled⟩ := fair start (by
    intro n lower
    obtain ⟨known, received, checked, a, authorized⟩ := requirements n lower
    exact ⟨.closeFollowup a t, _, ⟨a, rfl⟩,
      Step.closeFollowup (state n) a t known authorized (alwaysPending n lower) received checked⟩)
  have closes := steps n
  rw [scheduled] at closes
  exact never ⟨n + 1, by omega, close_step_resolves_followup closes⟩

/-- 任务转入待议挂起时，必须存在结构化唤醒源并关闭空转执行会话。 -/
theorem park_requires_wakeup_and_closes_session {s next : State} {a : SessionId} {t : TaskId}
    (h : Step s (.park a t) next) :
    HasWakeupSource s t ∧ (next.task t).parked = true ∧
    (next.task t).sessionOpen = false ∧ (next.task t).process = .inactive := by
  cases h
  have permission : CanPark s a t := by assumption
  exact ⟨permission.2.2.2.2.2, by simp, by simp, by simp⟩

/-- 既无未决裁定依赖、无未满足派发前置、又无关联待办的任务不能挂起待议，须补登记或按边界归档。 -/
theorem no_wakeup_cannot_park {s next : State} {a : SessionId} {t : TaskId}
    (noWakeup : ¬ HasWakeupSource s t) :
    ¬ Step s (.park a t) next := by
  intro h
  exact noWakeup (park_requires_wakeup_and_closes_session h).1

theorem step_preserves_parked_closed {s next : State} {e : Event}
    (step : Step s e next) (inv : ParkedNoOpenSession s) : ParkedNoOpenSession next := by
  have keepSame : ∀ k v,
      (v.parked = true → v.phase = .queued ∧ v.sessionOpen = false ∧ v.process = .inactive) →
      ParkedNoOpenSession (updateTask s k v) := by
    intro k v hv t hk hp
    by_cases eq : t = k
    · subst eq
      simpa only [updateTask_same] using hv (by simpa only [updateTask_same] using hp)
    · simpa only [updateTask_other _ _ _ _ eq] using
        inv t hk (by simpa only [updateTask_other _ _ _ _ eq] using hp)
  have keepField : ∀ k v,
      (s.known k → (s.task k).parked = true →
        v.phase = .queued ∧ v.sessionOpen = false ∧ v.process = .inactive) →
      (v.parked = true → (s.task k).parked = true) →
      ParkedNoOpenSession (updateTask s k v) := by
    intro k v hv hpark t hk hp
    by_cases eq : t = k
    · subst eq
      have hp' : v.parked = true := by simpa only [updateTask_same] using hp
      simpa only [updateTask_same] using hv hk (hpark hp')
    · simpa only [updateTask_other _ _ _ _ eq] using
        inv t hk (by simpa only [updateTask_other _ _ _ _ eq] using hp)
  cases step with
  | userPrompt | finishItem | userReply | sessionExit | publish | withdraw | verifyResult | pageHealth | observe =>
    exact inv
  | createTask a k parent permission =>
    intro t hk hp
    by_cases eq : t = k
    · subst eq
      simp [updateTask, initialTask] at hp
    · have hk' : s.known t := hk.elim (fun h => False.elim (eq h)) id
      simpa [updateTask, eq] using inv t hk' (by simpa [updateTask, eq] using hp)
  | dispatch _ k _ =>
    apply keepSame
    intro hp
    cases hp
  | deliver _ k _ permission =>
    apply keepField
    · intro hk hpk
      have hq := (inv k hk hpk).1
      rw [permission.2.2.1] at hq
      cases hq
    · exact id
  | review _ k _ _ _ hr =>
    apply keepField
    · intro hk hpk
      have hq := (inv k hk hpk).1
      rw [hr] at hq
      cases hq
    · exact id
  | merge _ k _ | autoMerge k _ =>
    apply keepField
    · intro hk hpk
      exact inv k hk hpk
    · exact id
  | mergeProducer _ k _ =>
    apply keepField
    · intro hk hpk
      exact inv k hk hpk
    · exact id
  | requeue _ k _ _ hr _ _ _ =>
    apply keepField
    · intro hk hpk
      have hq := (inv k hk hpk).1
      rw [hr] at hq
      cases hq
    · exact id
  | park _ k _ =>
    apply keepSame
    intro _
    exact ⟨rfl, rfl, rfl⟩
  | unpark _ k _ _ _ =>
    apply keepSame
    intro hp
    cases hp
  | workerInterrupted k _ hr _ | workerCancelled k _ hr =>
    apply keepField
    · intro hk hpk
      have hq := (inv k hk hpk).1
      rw [hr] at hq
      cases hq
    · exact id
  | recover _ k permission =>
    apply keepField
    · intro hk hpk
      have hq := (inv k hk hpk).1
      rw [permission.2.2.1] at hq
      cases hq
    · exact id
  | archive _ k time _ _ _ | ackAutoMerge _ k time _ _ _ =>
    unfold archived
    split <;> (apply keepSame; intro hp; cases hp)
  | registerFollowup _ k _ _ _ _ | closeFollowup _ k _ _ _ _ _ =>
    apply keepField
    · intro hk hpk
      exact inv k hk hpk
    · exact id

/-- 可达安全不变量：任何挂起在待议态的任务都不会占用开着的空转执行会话。 -/
theorem reachable_parked_no_open_session {s : State} (h : Reachable s) :
    ParkedNoOpenSession s := by
  induction h with
  | initial s hi =>
    intro t hk hp
    have hfalse := (hi.1 t hk).2.2.2.2.2.2.2.2.2.2
    rw [hfalse] at hp
    cases hp
  | next _ hs ih => exact step_preserves_parked_closed hs ih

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
#print axioms auto_merged_requires_ack
#print axioms fair_followup_resolution
#print axioms fair_followup_witness_exists
#print axioms handoff_event_fairness_insufficient
#print axioms role_fair_followup_across_handoffs
#print axioms park_requires_wakeup_and_closes_session
#print axioms no_wakeup_cannot_park
#print axioms reachable_parked_no_open_session
#print axioms recover_requires_interrupted_worker
#print axioms split_archive_requires_successor
#print axioms archived_phase_is_permanent

end ShiftBoss
