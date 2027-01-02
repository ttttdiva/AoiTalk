namespace FormalSpecs.Vellium

-- For a single reader, JSON parsing and identity resolution are external.
inductive Attendance where
  | missing
  | malformed
  | recorded (present : Bool)

def wasPresent (snapshot : Attendance) (absent : Bool) : Bool :=
  match snapshot with
  | .missing => !absent
  | .malformed => false
  | .recorded present => present

theorem replayStable (s : Attendance) (h : s ≠ .missing) (before after : Bool) :
    wasPresent s before = wasPresent s after := by
  cases s with
  | missing => exact False.elim (h rfl)
  | malformed => rfl
  | recorded _ => rfl

-- Accepted AoiTalk history has a stricter rule than the draft fallback.
-- eligible includes status, revision, dependencies and all other projection checks.
def visible (sameScope sameSpeaker eligible : Bool) (s : Attendance) : Bool :=
  sameScope && sameSpeaker && eligible && wasPresent s true

theorem requiresRecordedPresence (scope speaker eligible : Bool) (s : Attendance)
    (h : visible scope speaker eligible s = true) :
    scope = true ∧ speaker = true ∧ eligible = true ∧ s = .recorded true := by
  cases s with
  | missing => simp [visible, wasPresent] at h
  | malformed => simp [visible, wasPresent] at h
  | recorded present =>
    cases present <;> simp_all [visible, wasPresent, and_assoc]

theorem reachable : visible true true true (.recorded true) = true := rfl

end FormalSpecs.Vellium
