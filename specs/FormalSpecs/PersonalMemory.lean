/- 入力の所有者・所属範囲・有効期限は保存側が確定する。 -/
namespace AoiTalk.PersonalMemory

inductive Scope where
  | user | project | task | session | character | global
  deriving DecidableEq

structure Record where
  owner : Nat
  scope : Scope
  scopeId : Nat
  active : Bool
  unexpired : Bool
  structuredFact : Bool
  version : Nat

def visible (actor : Nat) (r : Record) : Bool :=
  r.owner == actor && decide (r.scope = .user) && r.scopeId == actor &&
    r.active && r.unexpired

def canCorrect (actor expected : Nat) (r : Record) : Bool :=
  visible actor r && !r.structuredFact && r.version != 0 && r.version == expected

theorem personalOnly {actor : Nat} {r : Record} (h : visible actor r = true) :
    r.owner = actor ∧ r.scope = .user ∧ r.scopeId = actor ∧
    r.active = true ∧ r.unexpired = true := by
  simpa [visible, and_assoc] using h

theorem noCrossScope (actor : Nat) (r : Record) (other : r.scope ≠ .user) :
    visible actor r = false := by
  simp [visible, other]

theorem correctionRequiresCurrent {actor expected : Nat} {r : Record}
    (h : canCorrect actor expected r = true) :
    visible actor r = true ∧ r.structuredFact = false ∧ r.version ≠ 0 ∧ r.version = expected := by
  simpa [canCorrect, and_assoc] using h

theorem oldVersionCannotBeReused (actor expected : Nat) (r : Record) :
    canCorrect actor expected {r with active := false} = false := by
  simp [canCorrect, visible]

theorem editableExample : canCorrect 7 3 ⟨7, .user, 7, true, true, false, 3⟩ = true := by decide

/- 構造化項目は本文訂正とは別の経路。本人のUIと会話中のツールは、
   同じ項目をロックしてから同じ現行版を照合する。 -/
inductive Origin where
  | manual
  | chat (currentOwnerEvidence : Bool)

def hasEvidence : Origin → Bool
  | .manual => true
  | .chat evidence => evidence

def replaceFact (actor expected : Nat) (source : Origin) (r : Record) : Option Record :=
  if visible actor r && r.structuredFact && hasEvidence source &&
      r.version != 0 && r.version == expected then
    some {r with version := r.version + 1}
  else none

theorem factRequiresOwnerAndVersion {actor expected : Nat} {source : Origin} {r next : Record}
    (ok : replaceFact actor expected source r = some next) :
    visible actor r = true ∧ r.structuredFact = true ∧ hasEvidence source = true ∧
    expected ≠ 0 ∧ r.version = expected ∧ next.version = expected + 1 := by
  unfold replaceFact at ok
  split at ok
  · rename_i h
    simp [and_assoc] at h
    obtain ⟨vis, fact, evidence, nonzero, eq⟩ := h
    cases ok
    exact ⟨vis, fact, evidence, eq ▸ nonzero, eq, by simp [eq]⟩
  · contradiction

theorem noSecondWriter {actor expected : Nat} {source : Origin} {r next : Record}
    (ok : replaceFact actor expected source r = some next) (other : Origin) :
    replaceFact actor expected other next = none := by
  have newer := (factRequiresOwnerAndVersion ok).2.2.2.2.2
  simp [replaceFact, newer]

theorem missingQuoteRejected (actor expected : Nat) (r : Record) :
    replaceFact actor expected (.chat false) r = none := by
  simp [replaceFact, hasEvidence]

theorem sharedFactExample :
    replaceFact 7 3 (.chat true) ⟨7, .user, 7, true, true, true, 3⟩ =
      some ⟨7, .user, 7, true, true, true, 4⟩ ∧
    replaceFact 7 4 .manual ⟨7, .user, 7, true, true, true, 4⟩ =
      some ⟨7, .user, 7, true, true, true, 5⟩ := by
  simp [replaceFact, visible, hasEvidence]

end AoiTalk.PersonalMemory
