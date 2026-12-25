# ShiftBoss 工作流规则维护与 Lean 验证

## 分层单源边界

- **工作流核心规则（Lean 单源主导）**：[tools/formal/Rules.lean](../../tools/formal/Rules.lean) 是工作流本体（职责定位、双方行为准则、权限边界与生命周期，即 `§1`–`§4`）的唯一规则源。修改核心条款时直接在 `Rules.lean` 的 `@original` 注释与相邻的 Lean 定义中同步维护，并保持 `@clause` 锚点与章节/条目号对齐。
- **日常操作与参考手册（纯 Markdown 独立维护）**：[src/shiftboss/docs/OPERATIONS.md](../../src/shiftboss/docs/OPERATIONS.md) 独立维护工具入口与目录布局（`§1`）、命令/配置与操作细则（`§2`）、通用开发约束（`§3`）与写法/沟通协议（`§4`），不进 Lean。独立的 `DONE.md`、`RECOVERY.md` 与任务书模板仍按原路径维护。

## 导出阅读视图与一致性检查

日常协作可直接读[随包分发的核心规则视图](../../src/shiftboss/docs/README.md)与[日常操作手册](../../src/shiftboss/docs/OPERATIONS.md)，两者均由现有 Python 安装入口一并同步到项目。

在 ShiftBoss 仓库根目录运行导出与一致性校验（单元测试 [test_formal_clauses.py](../../tests/test_formal_clauses.py) 也会自动执行 `--check` 与 `@clause` 锚点核验）：

```sh
python -B tools/formal/export_markdown.py
python -B tools/formal/export_markdown.py --check
```

## 可选的 Lean 证明检查

在 ShiftBoss 仓库根目录运行以下命令。Lean 版本取自 `tools/formal/lean-toolchain`，临时产物放在系统临时目录。安装、派发、合入和常驻验证均照常使用现有的 Python 入口，无需安装 Lean。

```sh
(
  set -eu
  formal_build=$(mktemp -d)
  trap 'test ! -f "$formal_build/Rules.olean" || unlink "$formal_build/Rules.olean"; rmdir "$formal_build"' EXIT
  cd tools/formal
  lean -o "$formal_build/Rules.olean" Rules.lean
  LEAN_PATH="$formal_build" lean DependencySearch.lean
)
```

Lean 重新验证证明项，编译警告按错误处理。关键命题用 `#print axioms` 列出依赖，本版这些命题只依赖 Lean 标准公理。有限搜索（[DependencySearch.lean](../../tools/formal/DependencySearch.lean)）证明指定规模内的所有有向边关系均被枚举，包括自依赖；它复用主模型的派发前置，证明每项报告的终点可达且无后继。

## 当前验证状态

| 状态 | 命题或范围 |
|---|---|
| 已证明 | 可达状态中至多一个甲方会话有权。工作副本绑定和任务书写权约束乙方操作，等待一个裁定时独立条目仍可继续。 |
| 已证明 | 用户取消的执行会话不能通过恢复接回。拆分归档需要带来源的后继任务，已归档任务不会重新在办。 |
| 已证明 | 普通后台红与失败队列不阻断独立派发，普通红不阻断合入。必要的快速检查失败会拒绝手动和自动合入，改检查的线不能自动合入。 |
| 已证明 | 自动合入后任务进入待复核态：普通归档与重排均被阻止，须由当值甲方 ack 归档。 |
| 已证明 | 任务转入待议挂起时须存在结构化唤醒源（未决裁定依赖、未满足派发前置或关联待办）并关闭空转执行会话；无唤醒源的任务不能挂起待议；所有可达状态中挂起待议的任务均不持有开着的空转会话。 |
| 已证明 | 修复合入并归档后，旧问题退出处理队列，证据仍可查阅。旧观测和未含修复的版本不会重新加入，含修复版本的新观测会成为可处理问题。仅发布后补的归档不会自动登记补核。 |
| 已证明 | 核对证据和所需发布物持续可用，同一会话持续有权且该会话的关闭动作满足弱公平（且已构造非空可达见证轨迹避免真空真理）时，登记的补核最终可关闭。 |
| 已证明 | 允许当值会话频繁交接时，若弱公平施加在「由当前任意当值会话关闭该任务补核」这一动作类上，登记的补核仍必然最终关闭。 |
| 已证伪 | 每条未归档线总能立即执行本线动作。固定前置可以形成闭合等待集合。 |
| 已证伪 | 已登记的后补核始终有当值会话。授权会话退出可以留下待办而暂时无人有权。即使所有前置持续满足，缺少调度公平性也可以无限延后。 |
| 已证伪 | 允许当值会话频繁交接时，仅靠按固定会话定义的事件级弱公平足以保证补核关闭（两会话交替接管权限会使任一固定会话的关闭动作都不持续可执行）。 |
| 尚未形式化 | 拆分对原合同余项的覆盖、宿主恢复协议、实际 Git 事务、发布源追溯和若干工具协议细节。 |

本模型覆盖 37 处与协议逻辑直接相关的条款投影，以自然语言工作流规范本身为检查对象，不负责验证 Python 实现。模型中的证据、工作副本匹配、检查回执和修复来源关系由环境提供；反例说明当前规则投影能允许的执行，生产工具是否存在同一条路径须另查。
