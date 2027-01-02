namespace AttemptUsage

-- A checkpoint covers the entire attempt. Only a new process contributes a delta.
inductive Report where
  | delta (n : Nat)
  | cumulative (n : Nat)

def accept (saved : Nat) : Report → Nat
  | .delta n => saved + n
  | .cumulative n => n

theorem resumed (saved next : Nat) :
    accept saved (.delta next) = accept saved (.cumulative (saved + next)) := rfl

theorem replay (saved latest : Nat) :
    accept (accept saved (.cumulative latest)) (.cumulative latest) =
    accept saved (.cumulative latest) := rfl

theorem independent (other saved next : Nat) :
    other + accept saved (.delta next) = other + saved + next :=
  (Nat.add_assoc other saved next).symm

end AttemptUsage
