namespace Billing

-- Amounts in USD micros, after rounding each reservation upward.
def withinCap (monthly balance held charge : Nat) : Prop :=
  0 < charge ∧ held + charge ≤ min monthly balance

theorem parallel_cap (month balance held a b : Nat)
    (ceiling : month ≤ 10000000)
    (first : withinCap month balance held a)
    (second : withinCap month balance (held + a) b) :
    held + a + b ≤ 10000000 ∧ held + a + b ≤ balance ∧ held < held + a ∧ held + a < held + a + b := by
  unfold withinCap at first second
  omega

theorem no_unknown_credit (month held charge : Nat) :
    ¬ withinCap month 0 held charge := by
  unfold withinCap
  omega

example : withinCap 10000000 500000 200000 300000 := by unfold withinCap; omega

-- A serialized pair of Gateway reservations against one free-tier snapshot.
-- Rolling spend includes existing holds. Only pending liabilities are
-- deducted from the provider balance, which already reflects settled usage.
def gatewayReserve (free : Bool) (used pending balance amount : Nat) : Prop :=
  free = true ∧ 0 < amount ∧ used + amount ≤ 5000000 ∧ pending + amount ≤ balance

theorem gateway_parallel (free : Bool) (used pending balance a b actualA actualB : Nat)
    (first : gatewayReserve free used pending balance a)
    (second : gatewayReserve free (used + a) (pending + a) balance b)
    (boundA : actualA ≤ a) (boundB : actualB ≤ b) :
    free = true ∧ used + actualA + actualB ≤ 5000000 ∧ pending + actualA + actualB ≤ balance := by
  unfold gatewayReserve at first second
  exact ⟨first.1, by omega, by omega⟩

example : gatewayReserve true 4000000 200000 1200000 1000000 := by
  unfold gatewayReserve
  exact ⟨rfl, by decide, by decide, by decide⟩

end Billing
