/- AoiDots モデル選出 5.2。実測済みの枠ごとの時刻を使う。
   positive は失敗した窓をすべて再確認できた最新の成功時刻。
   他の窓の測定、期限の到来、照会失敗だけでは更新しない。 -/
namespace AoiDots.QuotaRecovery

structure Meter where
  failed : Nat
  positive : Nat
  lastAttempt : Nat
  reset : Option Nat

def pending (m : Meter) (now : Nat) : Prop :=
  ¬ (m.failed < m.positive ∧ m.positive ≤ now)

def due (m : Meter) (now : Nat) : Prop :=
  pending m now ∧
    (m.lastAttempt + 3600 ≤ now ∨ ∃ t, m.reset = some t ∧ m.lastAttempt < t ∧ t ≤ now)

def usable (blocked required : List Nat) : Prop :=
  ∀ pool ∈ required, pool ∉ blocked

theorem pendingUntilObserved (m : Meter) (now : Nat)
    (h : m.positive ≤ m.failed) :
    pending {m with lastAttempt := now} (now + 3600) := by
  intro recovered
  exact Nat.not_lt.mpr h recovered.1

theorem resetRequiresCheck {m : Meter} {now reset : Nat}
    (h : pending m now) (clock : m.reset = some reset)
    (crossed : m.lastAttempt < reset) (arrived : reset ≤ now) :
    due m now :=
  ⟨h, Or.inr ⟨reset, clock, crossed, arrived⟩⟩

theorem sharedWindowBlocks {blocked required : List Nat} {pool : Nat}
    (held : pool ∈ blocked) (uses : pool ∈ required) :
    ¬ usable blocked required := fun openRoute => openRoute pool uses held

theorem unrelatedRemainsAvailable {blocked required : List Nat} {pool : Nat}
    (available : usable blocked required) (independent : pool ∉ required) :
    usable (pool :: blocked) required := by
  intro other uses held
  rcases List.mem_cons.mp held with same | prior
  · exact independent (same ▸ uses)
  · exact available other uses prior

end AoiDots.QuotaRecovery
