/- Web / Android の認可済みの「今すぐ実行」。
   対象は同一の接続先・利用者・自動化に対する直列の操作。Nat は不透明な識別子。
   端末の未確定番号は再起動後も保持され、受付側は同じ要求を行ロック下で照合する。
   通信の成功やジョブの完了は仮定しない。 -/
namespace AoiTalk.AutomationManual

structure Scope where
  endpoint : Nat
  owner : Nat
  definition : Nat
  deriving DecidableEq

structure Request where
  scope : Scope
  number : Nat
  deriving DecidableEq

abbrev Pending := Scope → Option Nat
abbrev Receipts := Request → Option Nat

def update (pending : Pending) (scope : Scope) (value : Option Nat) : Pending :=
  fun other => if other = scope then value else pending other

structure Attempt where
  stored : Pending
  outgoing : Option Request

/- ready は既存番号の読出しと、必要なら新規番号の保存・読戻しが成功したこと。
   番号が残っていれば生成候補を採用せず、その番号を再送する。 -/
def prepare (pending : Pending) (scope : Scope) (seen : Option Nat)
    (candidate : Nat) (ready : Bool) : Attempt :=
  if ready = true ∧ pending scope = seen then
    let number := seen.getD candidate
    ⟨update pending scope (some number), some ⟨scope, number⟩⟩
  else
    ⟨pending, none⟩

inductive Resolution where
  | unknown | confirmedReceipt | explicitNewRun
  deriving DecidableEq

/- 受領確認と別実行の明示確認だけが一致する番号を解放する。
   Android の明示置換は解放と次の保存を一続きで行う。 -/
def resolve (pending : Pending) (request : Request) (reason : Resolution) : Pending :=
  if reason ≠ .unknown ∧ pending request.scope = some request.number then
    update pending request.scope none
  else
    pending

/- 自動化の定義をロックして同じ manual 番号を照合する。新規の受付だけが行を増やす。 -/
def accept (receipts : Receipts) (request : Request) (newId : Nat) : Receipts × Nat :=
  match receipts request with
  | some existing => (receipts, existing)
  | none => (fun other => if other = request then some newId else receipts other, newId)

theorem storedBeforeSend (pending : Pending) (scope : Scope) (seen : Option Nat)
    (candidate : Nat) (ready : Bool) (sent : Request)
    (outgoing : (prepare pending scope seen candidate ready).outgoing = some sent) :
    sent.scope = scope ∧ (prepare pending scope seen candidate ready).stored sent.scope = some sent.number := by
  by_cases eligible : ready = true ∧ pending scope = seen
  · simp [prepare, eligible] at outgoing
    subst sent
    simp [prepare, eligible, update]
  · simp [prepare, eligible] at outgoing

theorem unavailableCannotSend (pending : Pending) (scope : Scope) (seen : Option Nat) (candidate : Nat) :
    (prepare pending scope seen candidate false).outgoing = none := by
  simp [prepare]

theorem staleCannotSend (pending : Pending) (scope : Scope) (seen : Option Nat)
    (candidate : Nat) (ready : Bool) (stale : pending scope ≠ seen) :
    (prepare pending scope seen candidate ready).outgoing = none := by
  simp [prepare, stale]

theorem otherScopeUnchanged (pending : Pending) (scope other : Scope)
    (seen : Option Nat) (candidate number : Nat) (ready : Bool) (reason : Resolution)
    (different : other ≠ scope) :
    (prepare pending scope seen candidate ready).stored other = pending other ∧
    resolve pending ⟨scope, number⟩ reason other = pending other := by
  constructor
  · unfold prepare
    split <;> simp [update, different]
  · unfold resolve
    split <;> simp [update, different]

theorem onlyMatchingConfirmation (pending : Pending) (request : Request)
    (scope : Scope) (number : Nat) (reason : Resolution)
    (present : pending scope = some number) (cleared : resolve pending request reason scope = none) :
    scope = request.scope ∧ number = request.number ∧ reason ≠ .unknown := by
  unfold resolve at cleared
  split at cleared
  · rename_i accepted
    by_cases same : scope = request.scope
    · subst scope
      exact ⟨rfl, Option.some.inj (present.symm.trans accepted.2), accepted.1⟩
    · simp [update, same, present] at cleared
  · simp [present] at cleared

theorem otherReceiptUnchanged (receipts : Receipts) (request other : Request) (fresh : Nat)
    (different : other ≠ request) :
    (accept receipts request fresh).1 other = receipts other := by
  unfold accept
  cases receipts request
  · simp [different]
  · rfl

theorem sameReceipt (receipts : Receipts) (request : Request) (first next : Nat) :
    accept (accept receipts request first).1 request next = accept receipts request first := by
  cases h : receipts request <;> simp [accept, h]

theorem lostReplyReusesRequest (pending : Pending) (receipts : Receipts) (scope : Scope)
    (number otherCandidate first next : Nat) (initial : pending scope = none) :
    let sent : Request := ⟨scope, number⟩
    let firstTry := prepare pending scope none number true
    let afterLoss := resolve firstTry.stored sent .unknown
    let retry := prepare afterLoss scope (afterLoss scope) otherCandidate true
    firstTry.outgoing = some sent ∧ afterLoss scope = some number ∧
      retry.outgoing = some sent ∧
      accept (accept receipts sent first).1 sent next = accept receipts sent first ∧
      resolve retry.stored sent .confirmedReceipt scope = none := by
  simp [prepare, initial, resolve, update, sameReceipt]

theorem pendingReplacement (pending : Pending) (scope : Scope)
    (old fresh : Nat) (current : pending scope = some old) (different : fresh ≠ old) :
    let prior : Request := ⟨scope, old⟩
    let released := resolve pending prior .explicitNewRun
    let replacement := prepare released scope none fresh true
    (prepare pending scope (some old) fresh true).outgoing = some prior ∧
      replacement.outgoing = some ⟨scope, fresh⟩ ∧
      resolve replacement.stored prior .confirmedReceipt scope = some fresh := by
  simp [prepare, resolve, update, current, different]

end AoiTalk.AutomationManual
