/- 同じノードと同じ属性に対する、認可済みの条件付き保存。
   none は値の不存在を表し、版指定を省略する旧クライアントは対象外。
   比較と保存をノードの行ロック下で順に実行することを仮定する。 -/
namespace AoiTalk.DocsField

structure Field where
  stamp : Nat
  value : Nat

def version (row : Option Field) : Option Nat := row.map Field.stamp

inductive Outcome where
  | saved (row : Option Field)
  | conflict (kept : Option Field) (draft : Option Nat)

def save (row : Option Field) (expected : Option Nat) (next : Nat)
    (draft : Option Nat) : Outcome :=
  if expected = version row then
    .saved (draft.map fun value => ⟨next, value⟩)
  else
    .conflict row draft

theorem conflictRetainsDraft (row : Option Field) (expected draft : Option Nat)
    (next : Nat) (stale : expected ≠ version row) :
    save row expected next draft = .conflict row draft := by
  simp [save, stale]

/- 先に確定した入力と後続の入力を入れ替えても同じ性質が成り立つ。
   同じ値を保存した場合でも、新しい版を発行すれば古い版を再利用できない。 -/
theorem onlyFirstWins (row : Option Field) (first next proposed : Nat)
    (other : Option Nat) (fresh : version row ≠ some first) :
    save row (version row) first (some proposed) = .saved (some ⟨first, proposed⟩) ∧
    save (some ⟨first, proposed⟩) (version row) next other =
      .conflict (some ⟨first, proposed⟩) other := by
  constructor
  · simp [save]
  · exact conflictRetainsDraft _ _ _ _ fresh

/- 保存時計が進んでいなければ、保管中の版の一単位後を発行する。 -/
def advance (previous clock : Nat) : Nat := max clock (previous + 1)

theorem repeatedClockCannotReuse (old stamp clock chosen next : Nat) (draft : Option Nat) :
    save (some ⟨advance stamp clock, chosen⟩) (version (some ⟨stamp, old⟩)) next draft =
      .conflict (some ⟨advance stamp clock, chosen⟩) draft := by
  apply conflictRetainsDraft
  have later : stamp < advance stamp clock := Nat.lt_of_succ_le (Nat.le_max_right _ _)
  simp [version, Nat.ne_of_lt later]

theorem firstInsert (first next a b : Nat) :
    save none none first (some a) = .saved (some ⟨first, a⟩) ∧
    save (some ⟨first, a⟩) none next (some b) =
      .conflict (some ⟨first, a⟩) (some b) := by
  simp [save, version]

theorem staleAfterClear (stamp next original replacement : Nat) :
    save (some ⟨stamp, original⟩) (some stamp) next none = .saved none ∧
    save none (some stamp) next (some replacement) = .conflict none (some replacement) := by
  simp [save, version]

end AoiTalk.DocsField
