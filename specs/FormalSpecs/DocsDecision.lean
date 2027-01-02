/- One canonical title after project, key and scope resolution.
   Pending and rejected alternatives leave the active title intact. -/
namespace DocsDecision

def update (prior next : Nat) (sameIdentity older approved confirmed alternative : Bool) : Nat :=
  if sameIdentity && !older && (!approved || confirmed) && !alternative then next else prior

theorem protectedTitle (p n : Nat) (same older alt : Bool) :
    update p n same older true false alt = p := by
  simp [update]

theorem separateScope (p n : Nat) (older approved confirmed alt : Bool) :
    update p n false older approved confirmed alt = p := by
  simp [update]

theorem alternativePreserves (p n : Nat) (same older approved confirmed : Bool) :
    update p n same older approved confirmed true = p := by
  simp [update]

theorem stalePreserves (p n : Nat) (same approved confirmed alt : Bool) :
    update p n same true approved confirmed alt = p := by
  simp [update]

theorem confirmedRevision (p n : Nat) :
    update p n true false true true false = n := by
  rfl

end DocsDecision
