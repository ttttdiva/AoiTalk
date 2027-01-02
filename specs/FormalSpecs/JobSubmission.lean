/- Settlement of a completed response. The broker validates the attempt
   identity, lease and schema before producing a receipt. -/
namespace AoiDots.JobSubmission

inductive Receipt where
  | missing | rejected | validated
  deriving DecidableEq

inductive Source where
  | receipt | body | prose | failed
  deriving DecidableEq

def settle (direct required validBody : Bool) (receipt : Receipt) : Source :=
  if direct then
    match receipt with
    | .validated => .receipt
    | .rejected => .failed
    | .missing => if required then .failed else .prose
  else if validBody then .body
  else if required then .failed else .prose

theorem bodyRequiresTextRoute (direct required validBody : Bool) (r : Receipt)
    (h : settle direct required validBody r = .body) : direct = false ∧ validBody = true := by
  cases direct <;> cases required <;> cases validBody <;> cases r <;> simp_all [settle]

theorem requiredNeedsReceipt (validBody : Bool) (r : Receipt) :
    settle true true validBody r ≠ .failed ↔ r = .validated := by
  cases r <;> simp [settle]

theorem noPromotionOnFailure (required validBody : Bool) :
    settle true required validBody .rejected = .failed := by rfl

theorem ordinaryReport (validBody : Bool) :
    settle true false validBody .missing = .prose := by rfl

end AoiDots.JobSubmission
