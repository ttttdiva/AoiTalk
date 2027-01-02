/- MobileCredential. A fresh, unique generation identifies one signed-in
   installation session, including a new login of the same account.
   SQLite transactions serialize the reads and writes below. -/
namespace AoiTalk.MobileCredential

structure Saved where
  generation : Nat
  token : Nat
  deriving DecidableEq

def refresh (live : Bool) (generation token : Nat) (slot : Option Saved) : Option Saved :=
  match slot with
  | none => none
  | some saved =>
    if live ∧ saved.generation = generation then some { saved with token } else slot

def disconnect (generation : Nat) (slot : Option Saved) : Option Saved :=
  match slot with
  | none => none
  | some saved => if saved.generation = generation then none else slot

theorem retiredCantRefresh (generation token : Nat) (slot : Option Saved) :
    refresh false generation token slot = slot := by
  cases slot <;> simp [refresh]

theorem currentCanRefresh (generation old newToken : Nat) :
    refresh true generation newToken (some ⟨generation, old⟩) =
    some ⟨generation, newToken⟩ := by
  simp [refresh]

theorem disconnectWins (live : Bool) (generation token : Nat) (slot : Option Saved) :
    disconnect generation (refresh live generation token slot) =
    disconnect generation slot ∧
    refresh live generation token (disconnect generation slot) =
    disconnect generation slot := by
  cases slot with
  | none => simp [disconnect, refresh]
  | some saved =>
    by_cases same : saved.generation = generation
    · cases live <;> simp [disconnect, refresh, same]
    · simp [disconnect, refresh, same]

theorem differentGenerationPreserved (live : Bool) (old token : Nat) (fresh : Saved)
    (distinct : fresh.generation ≠ old) :
    disconnect old (some fresh) = some fresh ∧
    refresh live old token (some fresh) = some fresh := by
  simp [disconnect, refresh, distinct]

/- Server-side comparison occurs in the UPDATE. The authenticated subject,
   password format and current password (or a required reset) have already
   been checked by the application. Failures leave the row unchanged. -/
structure Principal where
  owner : Nat
  active : Bool
  managedLocally : Bool
  version : Nat
  digest : Nat
  deriving DecidableEq

def rotate (row : Principal) (actor expected replacement : Nat) : Option Principal :=
  if row.owner = actor ∧ row.active ∧ row.managedLocally ∧ row.version = expected ∧ 0 < expected
  then some { row with version := row.version + 1, digest := replacement }
  else none

theorem rotatesOnlyCurrentLocal {row updated : Principal} {actor expected replacement : Nat}
    (h : rotate row actor expected replacement = some updated) :
    row.owner = actor ∧ row.active ∧ row.managedLocally ∧ row.version = expected ∧
    0 < expected ∧ updated.version = expected + 1 := by
  unfold rotate at h
  split at h
  · rename_i allowed
    rcases allowed with ⟨owner, active, managed, current, positive⟩
    cases h
    exact ⟨owner, active, managed, current, positive, by simp [current]⟩
  · cases h

theorem singleRotation {row updated : Principal} {actor expected first : Nat}
    (h : rotate row actor expected first = some updated) (second : Nat) :
    rotate updated actor expected second = none := by
  have fresh := (rotatesOnlyCurrentLocal h).2.2.2.2.2
  simp [rotate, fresh]

theorem currentOwnerMayRotate (owner previous updated : Nat) :
    rotate ⟨owner, true, true, 1, previous⟩ owner 1 updated =
    some ⟨owner, true, true, 2, updated⟩ := by
  simp [rotate]

end AoiTalk.MobileCredential

/- The Gateway records an idempotent reply for 300 seconds. An Android
   request is bounded to 30 seconds. Times below are whole seconds and
   started is a lower bound on the original acceptance time. -/
namespace AoiTalk.Gateway

structure Attempt where
  requestId : Nat
  started : Nat
  deriving DecidableEq

def retry (attempt : Attempt) (now : Nat) : Option Nat :=
  if attempt.started > 0 ∧ now ≥ attempt.started ∧ now - attempt.started < 300 - 30
  then some attempt.requestId else none

theorem retryPreservesReceipt {attempt : Attempt} {now id : Nat}
    (permitted : retry attempt now = some id)
    (accepted delay : Nat) (lower : attempt.started ≤ accepted) (bound : delay ≤ 30) :
    id = attempt.requestId ∧ now + delay < accepted + 300 := by
  unfold retry at permitted
  split at permitted
  · rename_i allowed
    cases permitted
    exact ⟨rfl, by omega⟩
  · cases permitted

theorem replayAfterUnknownOrExpiredStart (attempt : Attempt) (now : Nat)
    (invalid : attempt.started = 0 ∨ now < attempt.started ∨ attempt.started + 270 ≤ now) :
    retry attempt now = none := by
  unfold retry
  split
  · omega
  · rfl

theorem liveRecovery (id started : Nat) (known : 0 < started) :
    retry ⟨id, started⟩ (started + 269) = some id := by
  simp [retry, known]

/- The old SDK could retain a revoke receipt while it acquired a different
   grant. A matching token is excluded at import. Retrying the old operation
   clears only its own receipt, regardless of the newer exchange. -/
structure Slots where
  active : Option Nat
  exchange : Option Attempt
  revoking : Option Nat
  deriving DecidableEq

def upgrade (grant : Option Nat) (pending : Option Attempt) (revoking : Option Nat) : Slots :=
  ⟨if grant = revoking then none else grant, pending, revoking⟩

def acknowledged (s : Slots) : Slots := { s with revoking := none }

theorem revocationDoesNotResurrect (grant : Nat) (pending : Option Attempt) :
    (acknowledged (upgrade (some grant) pending (some grant))).active = none := by
  simp [acknowledged, upgrade]

theorem preservesNewGrant (previous current : Nat) (pending : Option Attempt)
    (different : current ≠ previous) :
    acknowledged (upgrade (some current) pending (some previous)) =
      ⟨some current, pending, none⟩ := by
  simp [acknowledged, upgrade, different]

end AoiTalk.Gateway
