/- Cancellation is defined over the original recurrence slots, represented
   by ordered wall-clock ticks. Displayed dates can move in either direction. -/
namespace AoiTalk.OccurrenceScope

inductive Scope where
  | single | future

structure Slot where
  original : Nat
  displayed : Nat

def cancelled (mode : Scope) (cut : Nat) (s : Slot) : Prop :=
  match mode with
  | .single => s.original = cut
  | .future => cut ≤ s.original

theorem moving_preserves_selection (mode : Scope) (cut : Nat) (s : Slot) (shown : Nat) :
    cancelled mode cut { s with displayed := shown } ↔ cancelled mode cut s := by
  cases mode <;> rfl

theorem earlier_survives (mode : Scope) (cut : Nat) (s : Slot) (h : s.original < cut) :
    ¬ cancelled mode cut s := by
  cases mode <;> simp only [cancelled] <;> omega

theorem later_survives_single (cut : Nat) (s : Slot) (h : cut < s.original) :
    ¬ cancelled .single cut s := by
  simp only [cancelled]
  omega

theorem materialization_excludes_future (cut : Nat) (s : Slot)
    (remaining : s.original < cut) (removed : cancelled .future cut s) : False := by
  exact earlier_survives .future cut s remaining removed

end AoiTalk.OccurrenceScope
