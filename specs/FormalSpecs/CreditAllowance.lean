namespace CreditAllowance

/-!
Formal model of the shared granted-credit USD ledger with signed safety offset
(`safetyOffsetMicros ≤ 0`, default `-1_200_000` for `-1.2 USD`) and dynamic
effective cap (`max 0 (grantMicros + safetyOffsetMicros)`).

Units are USD microdollars (`1 USD = 1_000_000` micros).
-/

inductive ReservationStatus where
  | reserved
  | settled
  | released
  | uncertain
  deriving DecidableEq, Repr

structure AllowanceConfig where
  enabled : Bool
  grantConfirmed : Bool
  grantExpired : Bool
  grantMicros : Nat
  /-- Signed adjustment in USD microdollars. Must satisfy `safetyOffsetMicros ≤ 0`. -/
  safetyOffsetMicros : Int
  balanceConfirmed : Bool
  balanceMicros : Nat
  autoRechargeOffConfirmed : Bool
  externalLimitConfirmed : Bool
  externalLimitMicros : Nat
  externalMonthSpendMicros : Nat
  externalReserveMicros : Nat
  untrackedUnknown : Bool
  deriving DecidableEq, Repr

structure LedgerState where
  periodUsedMicros : Nat
  sinceBalanceMicros : Nat
  sinceExternalMicros : Nat
  reservedMicros : Nat
  uncertainMicros : Nat
  deriving DecidableEq, Repr

/-- Dynamic effective cap: `max(0, actual_grant + signed_safety_offset)`. No fixed cap is persisted. -/
def effectiveCapMicros (cfg : AllowanceConfig) : Nat :=
  Int.toNat ((cfg.grantMicros : Int) + cfg.safetyOffsetMicros)

def confirmationsReady (cfg : AllowanceConfig) : Bool :=
  cfg.enabled &&
  cfg.grantConfirmed &&
  !cfg.grantExpired &&
  cfg.balanceConfirmed &&
  cfg.autoRechargeOffConfirmed &&
  cfg.externalLimitConfirmed &&
  !cfg.untrackedUnknown &&
  (cfg.safetyOffsetMicros ≤ 0)

def capHeadroom (cfg : AllowanceConfig) (st : LedgerState) : Nat :=
  effectiveCapMicros cfg - (st.periodUsedMicros + st.reservedMicros + st.uncertainMicros)

def balanceHeadroom (cfg : AllowanceConfig) (st : LedgerState) : Nat :=
  cfg.balanceMicros - (st.sinceBalanceMicros + st.reservedMicros + st.uncertainMicros)

def externalHeadroom (cfg : AllowanceConfig) (st : LedgerState) : Nat :=
  cfg.externalLimitMicros -
    (cfg.externalMonthSpendMicros + cfg.externalReserveMicros +
      st.sinceExternalMicros + st.reservedMicros + st.uncertainMicros)

def availableMicros (cfg : AllowanceConfig) (st : LedgerState) : Nat :=
  if confirmationsReady cfg then
    Nat.min (capHeadroom cfg st) (Nat.min (balanceHeadroom cfg st) (externalHeadroom cfg st))
  else
    0

def reserve (cfg : AllowanceConfig) (st : LedgerState) (estimateMicros : Nat) : Option LedgerState :=
  if estimateMicros > 0 && confirmationsReady cfg && estimateMicros ≤ availableMicros cfg st then
    some { st with reservedMicros := st.reservedMicros + estimateMicros }
  else
    none

/-- Total held exposure for a reservation status. -/
def heldExposure (status : ReservationStatus) (estimateMicros actualMicros : Nat) : Nat :=
  match status with
  | .reserved => estimateMicros
  | .uncertain => estimateMicros
  | .settled => actualMicros
  | .released => 0

/-- Legal state transitions for a single reservation. `uncertain` can never transition to `released`. -/
def canTransition : ReservationStatus → ReservationStatus → Bool
  | .reserved, .settled => true
  | .reserved, .released => true
  | .reserved, .uncertain => true
  | .uncertain, .settled => true
  | _, _ => false

/-- Daily free token eligibility is orthogonal to monthly granted-credit state. -/
def dailyFreeAdmitted (dailyFreeOpen : Bool) (_monthlyCfg : AllowanceConfig) : Bool :=
  dailyFreeOpen

theorem signed_offset_never_exceeds_grant (cfg : AllowanceConfig)
    (hneg : cfg.safetyOffsetMicros ≤ 0) :
    effectiveCapMicros cfg ≤ cfg.grantMicros := by
  unfold effectiveCapMicros
  omega

theorem unconfirmed_never_reserves (cfg : AllowanceConfig) (st : LedgerState) (est : Nat)
    (hclosed : confirmationsReady cfg = false) :
    reserve cfg st est = none := by
  simp [reserve, hclosed]

theorem reserve_preserves_cap_bound (cfg : AllowanceConfig) (st st' : LedgerState) (est : Nat)
    (h : reserve cfg st est = some st') :
    st'.periodUsedMicros + st'.reservedMicros + st'.uncertainMicros ≤ effectiveCapMicros cfg := by
  unfold reserve at h
  split at h
  · rename_i hcond
    injection h with hst
    subst hst
    simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond
    rcases hcond with ⟨⟨hpos, hready⟩, hle⟩
    unfold availableMicros capHeadroom at hle
    simp only [hready, ↓reduceIte] at hle
    have hcap : est ≤ effectiveCapMicros cfg - (st.periodUsedMicros + st.reservedMicros + st.uncertainMicros) :=
      Nat.le_trans hle (Nat.min_le_left _ _)
    dsimp only
    omega
  · cases h

theorem reserve_preserves_balance_bound (cfg : AllowanceConfig) (st st' : LedgerState) (est : Nat)
    (h : reserve cfg st est = some st') :
    st'.sinceBalanceMicros + st'.reservedMicros + st'.uncertainMicros ≤ cfg.balanceMicros := by
  unfold reserve at h
  split at h
  · rename_i hcond
    injection h with hst
    subst hst
    simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond
    rcases hcond with ⟨⟨hpos, hready⟩, hle⟩
    unfold availableMicros balanceHeadroom at hle
    simp only [hready, ↓reduceIte] at hle
    have hbal : est ≤ cfg.balanceMicros - (st.sinceBalanceMicros + st.reservedMicros + st.uncertainMicros) :=
      Nat.le_trans hle (Nat.le_trans (Nat.min_le_right _ _) (Nat.min_le_left _ _))
    dsimp only
    omega
  · cases h

theorem reserve_preserves_external_bound (cfg : AllowanceConfig) (st st' : LedgerState) (est : Nat)
    (h : reserve cfg st est = some st') :
    cfg.externalMonthSpendMicros + cfg.externalReserveMicros +
      st'.sinceExternalMicros + st'.reservedMicros + st'.uncertainMicros ≤ cfg.externalLimitMicros := by
  unfold reserve at h
  split at h
  · rename_i hcond
    injection h with hst
    subst hst
    simp only [Bool.and_eq_true, decide_eq_true_eq] at hcond
    rcases hcond with ⟨⟨hpos, hready⟩, hle⟩
    unfold availableMicros externalHeadroom at hle
    simp only [hready, ↓reduceIte] at hle
    have hext : est ≤ cfg.externalLimitMicros -
        (cfg.externalMonthSpendMicros + cfg.externalReserveMicros +
          st.sinceExternalMicros + st.reservedMicros + st.uncertainMicros) :=
      Nat.le_trans hle (Nat.le_trans (Nat.min_le_right _ _) (Nat.min_le_right _ _))
    dsimp only
    omega
  · cases h

theorem uncertain_never_releases :
    canTransition .uncertain .released = false := by
  rfl

theorem uncertain_keeps_estimate_held (est act : Nat) :
    heldExposure .uncertain est act = est := by
  rfl

theorem daily_free_independent_of_monthly_credit (dailyOpen : Bool) (cfg1 cfg2 : AllowanceConfig) :
    dailyFreeAdmitted dailyOpen cfg1 = dailyFreeAdmitted dailyOpen cfg2 := by
  rfl

end CreditAllowance
