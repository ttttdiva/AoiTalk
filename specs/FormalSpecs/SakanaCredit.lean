namespace SakanaCredit

-- All amounts are in millionths of a US dollar.
def limit : Nat := 9500000
def margin : Nat := 500000

structure Ledger where
  available : Nat
  pending : List Nat
  spent : Nat

def initial : Ledger := ⟨limit, [], 0⟩

def WithinLimit (s : Ledger) : Prop :=
  s.available + s.pending.sum + s.spent ≤ limit

-- A successful reservation is required for each dispatch.
def reserve (s : Ledger) (active : Bool) (balance : Option Nat) (bound : Nat) :
    Option Ledger :=
  match active, balance with
  | true, some b =>
    let room := min s.available (b - margin)
    if 0 < bound ∧ bound ≤ room then
      some ⟨room - bound, bound :: s.pending, s.spent⟩
    else none
  | _, _ => none

theorem expired (s : Ledger) (b : Option Nat) (n : Nat) :
    reserve s false b n = none := rfl

theorem unknownBalance (s : Ledger) (active : Bool) (n : Nat) :
    reserve s active none n = none := by cases active <;> rfl

theorem preservesMargin {s t : Ledger} {b n : Nat}
    (h : reserve s true (some b) n = some t) :
    t.available + n + margin ≤ b := by
  simp [reserve] at h
  rcases h with ⟨⟨_, _⟩, rfl⟩
  simp only
  omega

-- Each pending entry represents a separate reservation. A verified completion
-- consumes exactly that entry, even if earlier requests have yet to complete.
inductive Step : Ledger → Ledger → Prop where
  | send {s t active balance bound} (ok : reserve s active balance bound = some t) :
      Step s t
  | observe (s : Ledger) (balance : Nat) :
      Step s { s with available := min s.available (balance - margin) }
  | settle {a cost n spent balance : Nat} {xs ys : List Nat} (fits : cost ≤ n) :
      Step ⟨a, xs ++ n :: ys, spent⟩ ⟨min (a + (n - cost)) (balance - margin), xs ++ ys, spent + cost⟩
  | uncertain (s : Ledger) : Step s s

theorem stepWithin {s t : Ledger} (safe : WithinLimit s) (h : Step s t) :
    WithinLimit t := by
  cases h with
  | send ok =>
    rename_i active balance bound
    cases active <;> cases balance <;> simp [reserve] at ok
    rcases ok with ⟨⟨_, _⟩, rfl⟩
    simp [WithinLimit] at *
    omega
  | observe s balance =>
    simp [WithinLimit] at *
    omega
  | settle fits =>
    simp [WithinLimit, List.sum_append] at *
    omega
  | uncertain => exact safe

inductive Reachable : Ledger → Prop where
  | start : Reachable initial
  | next {s t} : Reachable s → Step s t → Reachable t

theorem sharedCap {s : Ledger} (h : Reachable s) : WithinLimit s := by
  induction h with
  | start => exact Nat.le_refl limit
  | next _ step ih => exact stepWithin ih step

example : Reachable ⟨0, [4500000, 5000000], 0⟩ := by
  have first : Reachable ⟨4500000, [5000000], 0⟩ :=
    .next .start (.send (active := true) (balance := some 10000000) (bound := 5000000) rfl)
  exact .next first (.send (active := true) (balance := some 10000000) (bound := 4500000) rfl)

example : reserve initial true (some 10000000) 9500001 = none := rfl

end SakanaCredit
