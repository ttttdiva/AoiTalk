/- A row is locked before the user. now is read after both waits.
   Evidence (credential checks, registration and PKCE) is supplied by the runtime. -/
namespace AoiTalk.AuthHandoff

structure Source where
  owner : Nat
  generation : Nat
  deadline : Nat
  deriving DecidableEq

inductive Phase where
  | pending
  | authorized (source : Source)
  | consumed
  deriving DecidableEq

structure Evidence where
  active : Bool
  reset : Bool
  registered : Bool
  binding : Bool
  owner : Nat
  generation : Nat

def eligible (s : Source) (e : Evidence) (requestExpiry now : Nat) : Prop :=
  e.active = true ∧ e.reset = false ∧ e.registered = true ∧ e.binding = true ∧
  e.owner = s.owner ∧ e.generation = s.generation ∧ 0 < s.generation ∧
  now < requestExpiry ∧ now < s.deadline

instance (s : Source) (e : Evidence) (requestExpiry now : Nat) :
    Decidable (eligible s e requestExpiry now) := by
  unfold eligible
  infer_instance

def authorize (phase : Phase) (s : Source) (e : Evidence) (ends now : Nat) : Phase :=
  if phase = .pending ∧ eligible s e ends now then .authorized s else phase

def exchange (phase : Phase) (e : Evidence) (ends now : Nat) : Phase × Option Nat :=
  match phase with
  | .authorized s =>
    if eligible s e ends now then (.consumed, some (min s.deadline (now + 60)))
    else (phase, none)
  | _ => (phase, none)

theorem freshOnly {s : Source} {e : Evidence} {ends now expiry : Nat}
    (h : (exchange (.authorized s) e ends now).2 = some expiry) :
    eligible s e ends now ∧ now < expiry ∧ expiry ≤ s.deadline ∧ expiry ≤ now + 60 := by
  by_cases ok : eligible s e ends now
  · have bound : min s.deadline (now + 60) = expiry := by simpa [exchange, ok] using h
    have live := ok.2.2.2.2.2.2.2.2
    exact ⟨ok, by omega, by omega, by omega⟩
  · simp [exchange, ok] at h

theorem deniedPreserves {s : Source} {e : Evidence} {ends now : Nat}
    (h : ¬ eligible s e ends now) :
    exchange (.authorized s) e ends now = (.authorized s, none) := by
  simp [exchange, h]

theorem atMostOnce {p : Phase} {e : Evidence} {ends now expiry : Nat}
    (issued : (exchange p e ends now).2 = some expiry) (other : Evidence)
    (later : Nat) (next : Source) :
    exchange (authorize (exchange p e ends now).1 next other ends later)
      other ends later = (.consumed, none) := by
  cases p with
  | pending | consumed => simp [exchange] at issued
  | authorized s =>
    have ok := (freshOnly issued).1
    simp [exchange, ok, authorize]

theorem revocation {s : Source} {e : Evidence} (ends now : Nat)
    (h : e.generation ≠ s.generation) :
    exchange (.authorized s) e ends now = (.authorized s, none) := by
  exact deniedPreserves (fun ok => h ok.2.2.2.2.2.1)

theorem reachable :
    let e : Evidence := ⟨true, false, true, true, 1, 2⟩
    exchange (authorize .pending ⟨1, 2, 40⟩ e 35 30) e 35 34 = (.consumed, some 40) := by
  decide

end AoiTalk.AuthHandoff
