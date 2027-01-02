/- SHARED-RESOURCE: one exclusive slot with a queue already ordered by the ledger.
   IDs denote unique requests. A receipt identifies a confirmed end of use. -/
namespace AoiDots.SharedResource

structure Slot where
  holder : Option Nat
  queue : List Nat

structure Observation where
  connected : Bool
  paused : Bool
  receipt : Option Nat

def step (s : Slot) (o : Observation) : Slot :=
  let remaining := if s.holder = o.receipt then none else s.holder
  match remaining, s.queue with
  | none, head :: tail =>
    if o.connected && !o.paused then ⟨some head, tail⟩ else ⟨none, s.queue⟩
  | _, _ => ⟨remaining, s.queue⟩

-- A stale receipt from a previous holder cannot release the current one.
theorem noHandoff {id : Nat} (queue : List Nat) (o : Observation)
    (pending : o.receipt ≠ some id) :
    step ⟨some id, queue⟩ o = ⟨some id, queue⟩ := by
  simp [step, Ne.symm pending]

-- Includes any number of disconnects, reconnects, timeouts and resume attempts.
theorem holdAcrossReconnects (id : Nat) (queue : List Nat) (events : List Observation)
    (pending : ∀ o ∈ events, o.receipt ≠ some id) :
    events.foldl step ⟨some id, queue⟩ = ⟨some id, queue⟩ := by
  induction events with
  | nil => rfl
  | cons o rest ih =>
    rw [List.foldl_cons, noHandoff queue o (pending o (by simp))]
    exact ih (fun e h => pending e (List.mem_cons_of_mem _ h))

theorem noGrantWhileBlocked (s : Slot) (o : Observation)
    (blocked : o.connected = false ∨ o.paused = true) :
    (step s o).queue = s.queue ∧
    ((step s o).holder = none ∨ (step s o).holder = s.holder) := by
  have unavailable : (o.connected && !o.paused) = false := by
    rcases blocked with h | h <;> simp [h]
  cases s with
  | mk holder queue =>
    by_cases ended : holder = o.receipt
    · cases queue <;> simp [step, ended, unavailable]
    · cases holder <;> cases queue <;> simp [step, ended, unavailable]

theorem confirmedHandoff (id head : Nat) (tail : List Nat) :
    step ⟨some id, head :: tail⟩ ⟨true, false, some id⟩ = ⟨some head, tail⟩ := by
  simp [step]

theorem resumeAfterConfirmation (id head : Nat) (tail : List Nat) :
    let held : Slot := ⟨some id, head :: tail⟩
    let paused := step held ⟨true, true, some id⟩
    paused = ⟨none, head :: tail⟩ ∧
    step paused ⟨true, false, none⟩ = ⟨some head, tail⟩ := by
  simp [step]

-- VM admission is reevaluated at each scheduling pass. A channel denotes
-- one isolated conversation, including any unfinished release.
structure Pool where
  parents : Nat
  children : Nat
  channels : List Nat
  deriving DecidableEq

def admitChild (p : Pool) (limit channel : Nat) (allowance : Bool) : Pool :=
  if allowance && decide (p.children < limit) && !p.channels.contains channel then
    ⟨p.parents, p.children + 1, channel :: p.channels⟩
  else p

theorem allowanceBlocked (p : Pool) (n c : Nat) : admitChild p n c false = p := by
  simp [admitChild]

theorem parentIndependent (p : Pool) (n c : Nat) (ok : Bool) :
    (admitChild p n c ok).parents = p.parents := by
  unfold admitChild
  split <;> rfl

theorem childBound (p : Pool) (n c : Nat) (ok : Bool) (h : p.children ≤ n) :
    (admitChild p n c ok).children ≤ n := by
  unfold admitChild
  split
  · rename_i grant
    simp only [Bool.and_eq_true, decide_eq_true_eq] at grant
    exact Nat.succ_le_of_lt grant.1.2
  · exact h

theorem noDoubleLoan (p : Pool) (n c : Nat) :
    admitChild (admitChild p n c true) n c true = admitChild p n c true := by
  unfold admitChild
  split
  · simp
  · rfl

example : admitChild ⟨1, 7, [2]⟩ 8 3 true = ⟨1, 8, [3, 2]⟩ := by decide

-- A normal remote turn uses an authenticated binding only. The equipment
-- branch models an explicit VM child request under the same service checks.
def dispatch (p : Pool) (limit channel : Nat) (equipment allowance writer : Bool) : Pool :=
  if writer || !allowance || p.channels.contains channel then p
  else if equipment then admitChild p limit channel allowance
  else { p with channels := channel :: p.channels }

theorem conversationAtCapacity (p : Pool) (limit channel : Nat)
    (distinct : channel ∉ p.channels) :
    dispatch p limit channel false true false = { p with channels := channel :: p.channels } := by
  simp [dispatch, distinct]

theorem authExclusive (p : Pool) (limit channel : Nat) (equipment allowance : Bool) :
    dispatch p limit channel equipment allowance true = p := by
  simp [dispatch]

theorem equipmentStillBounded (p : Pool) (limit channel : Nat) (full : limit ≤ p.children) :
    dispatch p limit channel true true false = p := by
  simp [dispatch, admitChild, Nat.not_lt.mpr full]

theorem conversationNoReplay (p : Pool) (limit channel : Nat) :
    dispatch (dispatch p limit channel false true false) limit channel false true false =
    dispatch p limit channel false true false := by
  by_cases h : channel ∈ p.channels <;> simp [dispatch, h]

end AoiDots.SharedResource
