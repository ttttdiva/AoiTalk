/- A single browser transaction. Each event is evaluated inside the row lock.
   Credentials, PKCE, live account, audience, and expiry checks are external
   inputs to this finite model. Rejections preserve the current state. -/
namespace DirectHandoff

inductive Phase where
  | grant | started | authorized | consumed
  deriving DecidableEq

inductive Action where
  | start | authorize | callback
  deriving DecidableEq

def step (phase : Phase) (event : Action) (valid : Bool) : Phase × Bool :=
  match phase, event, valid with
  | .grant, .start, true => (.started, false)
  | .started, .authorize, true => (.authorized, false)
  | .authorized, .callback, true => (.consumed, true)
  | _, _, _ => (phase, false)

theorem issueOnlyOnce (s : Phase) (a : Action) (ok : Bool)
    (issued : (step s a ok).2 = true) :
    s = .authorized ∧ a = .callback ∧ ok = true ∧ (step s a ok).1 = .consumed := by
  cases s <;> cases a <;> cases ok <;> simp_all [step]

theorem replayDenied (a : Action) (ok : Bool) :
    step .consumed a ok = (.consumed, false) := by
  cases a <;> cases ok <;> rfl

theorem rejectedPreservesState (s : Phase) (a : Action) :
    step s a false = (s, false) := by
  cases s <;> cases a <;> rfl

theorem reachable :
    step (step (step .grant .start true).1 .authorize true).1 .callback true =
      (.consumed, true) := by rfl

end DirectHandoff
