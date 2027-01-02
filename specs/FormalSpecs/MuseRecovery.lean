/- One original request, with a serialized, durable send boundary. -/
namespace AoiDots.MuseRecovery

inductive Phase where
  | pinned | attempted | unsafeBinding | acknowledged
  deriving DecidableEq

def dispatch (phase : Phase) (sameRun original unseen : Bool) : Bool :=
  phase == .pinned && sameRun && original && unseen

def advance (phase : Phase) (sameRun original unseen : Bool) : Phase :=
  if dispatch phase sameRun original unseen then .attempted else phase

theorem dispatchRequiresPin (s : Phase) (r o h : Bool)
    (sent : dispatch s r o h = true) :
    s = .pinned ∧ r = true ∧ o = true ∧ h = true := by
  cases s <;> cases r <;> cases o <;> cases h <;> simp_all [dispatch]

theorem noReplay (s : Phase) (r o h r' o' h' : Bool)
    (sent : dispatch s r o h = true) :
    dispatch (advance s r o h) r' o' h' = false := by
  rw [advance, ite_eq_left sent]
  simp [dispatch]

theorem interruptedPinCanSend : dispatch .pinned true true true = true := by decide

end AoiDots.MuseRecovery
