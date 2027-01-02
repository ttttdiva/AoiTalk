namespace RouteRecovery

-- UTC timestamps. Evidence is already scoped to the route, with active
-- exhaustion checked independently of the historical failure.
def applies (now untilTime failure recovery : Nat) (quota exhausted : Bool) : Prop :=
  now < untilTime ∧ ¬ (quota = true ∧ exhausted = false ∧ failure < recovery ∧ recovery ≤ now)

theorem independent (now untilTime failure recovery : Nat) (exhausted : Bool) :
    applies now untilTime failure recovery false exhausted ↔ now < untilTime := by
  simp [applies]

theorem recovered (now untilTime failure recovery : Nat)
    (later : failure < recovery) (observed : recovery ≤ now) :
    ¬ applies now untilTime failure recovery true false := by
  simp [applies, later, observed]

theorem stale (now untilTime failure recovery : Nat) (exhausted : Bool)
    (old : recovery ≤ failure) :
    applies now untilTime failure recovery true exhausted ↔ now < untilTime := by
  simp [applies, Nat.not_lt.mpr old]

end RouteRecovery
