import Rules

set_option warningAsError true

/-!
# 派发前置的有限反例搜索

对指定数量的任务枚举全部有向图，包括自依赖。一步将满足派发前置的任务
直接抽象为归档，以忽略实施时间和其他门槛。派发前置使用 Rules 的同一语义，
因此结果表示固定依赖无法自行满足，不能替代主模型关于会话、发布或恢复路径的证明。
-/
namespace ShiftBoss.DependencySearch

abbrev Edge := Nat × Nat
abbrev Graph := List Edge
abbrev Done := List Nat

def allEdges (n : Nat) : Graph :=
  (List.range n).flatMap fun a => (List.range n).map fun b => (a, b)

def subsets {α : Type} : List α → List (List α)
  | [] => [[]]
  | x :: xs =>
      let rest := subsets xs
      rest ++ rest.map (fun ys => x :: ys)

theorem mem_allEdges (n a b : Nat) :
    (a, b) ∈ allEdges n ↔ a < n ∧ b < n := by
  simp [allEdges]

theorem filter_enumerated {α : Type} (edges : List α) (includeEdge : α → Bool) :
    edges.filter includeEdge ∈ subsets edges := by
  induction edges with
  | nil => simp [subsets]
  | cons edge edges found =>
    cases included : includeEdge edge <;> simp [subsets, included, found]

/-- 每一种有向边关系在有限范围内都有图代表，枚举不依赖手选场景。 -/
theorem every_bounded_graph_enumerated (n : Nat) (edge : Edge → Bool) :
    ∃ g, g ∈ subsets (allEdges n) ∧
      ∀ a b, (a, b) ∈ g ↔ a < n ∧ b < n ∧ edge (a, b) = true := by
  refine ⟨(allEdges n).filter edge, filter_enumerated _ _, ?_⟩
  intro a b
  simp [mem_allEdges, and_assoc]

/-- 用有限图替换主模型的派发前置和归档投影，其余状态保留。 -/
def graphState (s : State) (g : Graph) (done : Done) : State :=
  { s with
    dispatchDep := fun t p => (t, p) ∈ g
    task := fun t => { s.task t with phase := if t ∈ done then .archived else .queued } }

def ready (g : Graph) (done : Done) (t : Nat) : Bool :=
  g.all fun e => decide (e.1 ≠ t ∨ e.2 ∈ done)

theorem ready_correct (s : State) (g : Graph) (done : Done) (t : Nat) :
    ready g done t = true ↔ rule_3_2_6_dispatch (graphState s g done) t := by
  simp only [ready, List.all_eq_true, decide_eq_true_eq, rule_3_2_6_dispatch, graphState]
  constructor
  · intro h p dep
    have found := h (t, p) dep
    simp only [not_true_eq_false, ne_eq, false_or] at found
    simp [found]
  · intro h edge dep
    obtain ⟨source, target⟩ := edge
    by_cases same : source = t
    · subst source
      exact Or.inr (by simpa using h target dep)
    · exact Or.inl same

def next (n : Nat) (g : Graph) (done : Done) : List Done :=
  ((List.range n).filter fun t => !done.contains t && ready g done t).map fun t => t :: done

theorem next_correct (s : State) (n : Nat) (g : Graph) (done after : Done) :
    after ∈ next n g done ↔
      ∃ t, t < n ∧ t ∉ done ∧ rule_3_2_6_dispatch (graphState s g done) t ∧
        after = t :: done := by
  simp only [next, List.mem_map, List.mem_filter, List.mem_range, Bool.and_eq_true,
    Bool.not_eq_true', List.contains_eq_mem, decide_eq_false_iff_not, ready_correct s]
  constructor
  · rintro ⟨t, ⟨bound, absent, ready⟩, rfl⟩
    exact ⟨t, bound, absent, ready, rfl⟩
  · rintro ⟨t, bound, absent, ready, rfl⟩
    exact ⟨t, ⟨bound, absent, ready⟩, rfl⟩

/-- 逐层穷尽可走的次序。燃料用尽时，仍可继续的分支不会被报告为终点。 -/
def terminalStates (n : Nat) (g : Graph) : Nat → Done → List Done
  | 0, done => if (next n g done).isEmpty then [done] else []
  | fuel + 1, done =>
      match next n g done with
      | [] => [done]
      | successors => successors.flatMap (terminalStates n g fuel)

structure Finding where
  dependencies : Graph
  archived : Done
  waiting : List Nat
  deriving Repr

def search (n : Nat) : List Finding :=
  (subsets (allEdges n)).flatMap fun g =>
    (terminalStates n g n []).filterMap fun done =>
      let waiting := (List.range n).filter fun t => !done.contains t
      if waiting.isEmpty then none else some ⟨g, done, waiting⟩

inductive Progress (n : Nat) (g : Graph) : Done → Done → Prop where
  | refl (done : Done) : Progress n g done done
  | advance {start middle finish : Done} :
      middle ∈ next n g start → Progress n g middle finish → Progress n g start finish

theorem terminal_reachable_and_stuck (n : Nat) (g : Graph) (fuel : Nat) (start finish : Done)
    (reported : finish ∈ terminalStates n g fuel start) :
    Progress n g start finish ∧ next n g finish = [] := by
  induction fuel generalizing start with
  | zero =>
    unfold terminalStates at reported
    split at reported
    · rename_i empty
      obtain rfl : finish = start := by simpa using reported
      exact ⟨.refl _, List.isEmpty_iff.mp empty⟩
    · simp at reported
  | succ fuel ih =>
    unfold terminalStates at reported
    split at reported
    · rename_i empty
      obtain rfl : finish = start := by simpa using reported
      exact ⟨.refl _, empty⟩
    · rename_i successors reading
      obtain ⟨middle, member, rest⟩ := List.mem_flatMap.mp reported
      have moved : middle ∈ next n g start := by simpa [reading] using member
      obtain ⟨path, stuck⟩ := ih middle rest
      exact ⟨.advance moved path, stuck⟩

theorem finding_is_counterexample (s : State) (n : Nat) (finding : Finding)
    (reported : finding ∈ search n) :
    Progress n finding.dependencies [] finding.archived ∧
      ∃ t, t < n ∧ t ∉ finding.archived ∧
        ¬ rule_3_2_6_dispatch (graphState s finding.dependencies finding.archived) t := by
  obtain ⟨g, _, endpoint⟩ := List.mem_flatMap.mp reported
  obtain ⟨done, member, rendered⟩ := List.mem_filterMap.mp endpoint
  dsimp at rendered
  split at rendered
  · simp at rendered
  · rename_i nonempty
    injection rendered with eq
    subst finding
    obtain ⟨path, stuck⟩ := terminal_reachable_and_stuck n g n [] done member
    refine ⟨path, ?_⟩
    let waiting := (List.range n).filter fun t => !done.contains t
    have existsTask : ∃ t, t ∈ waiting := by
      cases h : waiting with
      | nil => exact False.elim (nonempty (by simpa [waiting] using congrArg List.isEmpty h))
      | cons t ts => exact ⟨t, by simp⟩
    obtain ⟨t, found⟩ := existsTask
    have waitingFacts : t < n ∧ t ∉ done := by simpa [waiting] using found
    refine ⟨t, waitingFacts.1, waitingFacts.2, ?_⟩
    intro ready
    have nextMember := (next_correct s n g done (t :: done)).2
      ⟨t, waitingFacts.1, waitingFacts.2, ready, rfl⟩
    simp [stuck] at nextMember

-- 输出两种规模的反例数。按终点路径计数，同一图可以有多个反例。
#eval (search 1).length
#eval (search 2).length
#eval (search 3).length

#print axioms ready_correct
#print axioms next_correct
#print axioms finding_is_counterexample
#print axioms every_bounded_graph_enumerated

end ShiftBoss.DependencySearch
