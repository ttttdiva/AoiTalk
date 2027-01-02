/- External v5, one authenticated owner/key. The atomic commit is abstract.
   Digest comparison, authorization and freshness are inputs supplied by the server. -/
namespace ExternalClip

inductive Outcome where
  | reject | replay | publish
  deriving DecidableEq

def submit (stored : Option Nat) (request : Nat) (authorized fresh : Bool) :
    Option Nat × Outcome :=
  if authorized then
    match stored with
    | some prior => (stored, if request = prior then .replay else .reject)
    | none => if fresh then (some request, .publish) else (none, .reject)
  else (stored, .reject)

theorem published_once (request : Nat) :
    submit none request true true = (some request, .publish) ∧
    ∀ next auth fresh, (submit (some request) next auth fresh).2 ≠ .publish := by
  constructor
  · rfl
  · intro next auth fresh
    cases auth <;> by_cases h : next = request <;> simp [submit, h]

theorem replay_after_change (request : Nat) (fresh : Bool) :
    submit (some request) request true fresh = (some request, .replay) := by
  simp [submit]

theorem conflict_preserves (prior request : Nat) (auth fresh : Bool) (h : request ≠ prior) :
    submit (some prior) request auth fresh = (some prior, .reject) := by
  cases auth <;> simp [submit, h]

theorem rejection_preserves (stored : Option Nat) (request : Nat) (fresh : Bool) :
    submit stored request false fresh = (stored, .reject) ∧
    submit none request true false = (none, .reject) := by
  exact ⟨rfl, rfl⟩

end ExternalClip
