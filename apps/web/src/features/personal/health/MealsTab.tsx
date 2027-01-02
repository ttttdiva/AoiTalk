import { createSignal, For, onSettled, Show } from 'solid-js';
import { SingleDateField } from '../../../DateField';
import { healthApi, type MealListResponse, type MealRecord } from './healthApi';
import h from './Health.module.css';

const SLOT_LABELS: Record<MealRecord['meal_slot'], string> = {
  breakfast: '朝食',
  lunch: '昼食',
  dinner: '夕食',
  snack: '間食',
  other: 'その他',
};

export function MealsTab(props: { onRefresh: () => void }) {
  const [data, setData] = createSignal<MealListResponse | null>(null);
  const [busy, setBusy] = createSignal(false);
  const [message, setMessage] = createSignal<string | null>(null);

  const [slot, setSlot] = createSignal<MealRecord['meal_slot']>('lunch');
  const [dateJst, setDateJst] = createSignal(new Date().toISOString().slice(0, 10));
  const [title, setTitle] = createSignal('');
  const [kcal, setKcal] = createSignal('');
  const [protein, setProtein] = createSignal('');
  const [salt, setSalt] = createSignal('');
  const [notes, setNotes] = createSignal('');

  const [editingId, setEditingId] = createSignal<string | null>(null);
  const [editKcal, setEditKcal] = createSignal('');
  const [editProtein, setEditProtein] = createSignal('');
  const [editSalt, setEditSalt] = createSignal('');

  async function loadMeals() {
    try {
      const res = await healthApi.listMeals();
      setData(res);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '食事記録の読み込みに失敗しました。');
    }
  }

  onSettled(() => {
    void loadMeals();
  });

  async function handlePhotoUpload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    setBusy(true);
    setMessage(null);
    try {
      const res = await healthApi.uploadMeal(file, slot(), dateJst() || undefined);
      setMessage(
        res.fallback_reason
          ? `食事写真を保存しました（${res.fallback_reason}）。必要に応じて手動で栄養値を入力できます。`
          : '食事写真から栄養を推定して保存しました。',
      );
      await loadMeals();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '食事写真のアップロードに失敗しました。');
    } finally {
      input.value = '';
      setBusy(false);
    }
  }

  async function submitManual(e: SubmitEvent) {
    e.preventDefault();
    if (!title().trim()) return;
    setBusy(true);
    setMessage(null);
    try {
      await healthApi.createMeal({
        eaten_date_jst: dateJst(),
        meal_slot: slot(),
        title: title().trim(),
        edited: {
          calories_kcal: kcal() ? Number(kcal()) : null,
          protein_g: protein() ? Number(protein()) : null,
          salt_g: salt() ? Number(salt()) : null,
        },
        notes: notes().trim(),
      });
      setTitle('');
      setKcal('');
      setProtein('');
      setSalt('');
      setNotes('');
      setMessage('食事を記録しました。');
      await loadMeals();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '食事の登録に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  function startEdit(meal: MealRecord) {
    setEditingId(meal.id);
    setEditKcal(meal.effective.calories_kcal !== null ? String(meal.effective.calories_kcal) : '');
    setEditProtein(meal.effective.protein_g !== null ? String(meal.effective.protein_g) : '');
    setEditSalt(meal.effective.salt_g !== null ? String(meal.effective.salt_g) : '');
  }

  async function saveEdit(meal: MealRecord) {
    setBusy(true);
    setMessage(null);
    try {
      await healthApi.updateMeal(meal.id, {
        edited: {
          calories_kcal: editKcal() ? Number(editKcal()) : null,
          protein_g: editProtein() ? Number(editProtein()) : null,
          fat_g: meal.effective.fat_g,
          carbs_g: meal.effective.carbs_g,
          salt_g: editSalt() ? Number(editSalt()) : null,
          fiber_g: meal.effective.fiber_g,
        },
      });
      setEditingId(null);
      setMessage('栄養値を修正しました（元の推定値は別枠で保持されます）。');
      await loadMeals();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '更新に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function removeMeal(id: string) {
    setBusy(true);
    setMessage(null);
    try {
      await healthApi.deleteMeal(id);
      setMessage('食事記録を削除しました。');
      await loadMeals();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '削除に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Show when={data()}>
        {(d) => (
          <p class={h.disclaimer}>
            {d().note}（記録日数: {d().recorded_days}日 / 未記録日数: {d().unrecorded_days}日 / 対象{d().window_days}日間）
          </p>
        )}
      </Show>

      <div class={h.grid2}>
        <section class={h.card} aria-label="食事写真の任意アップロード">
          <h2 class={h.cardTitle}>食事写真から記録（任意）</h2>
          <div class={h.formGrid}>
            <label class={h.field}>
              <span>日付</span>
              <SingleDateField label="日付" value={dateJst()} onChange={setDateJst} />
            </label>
            <label class={h.field}>
              <span>時間帯</span>
              <select value={slot()} onChange={(e) => setSlot(e.currentTarget.value as MealRecord['meal_slot'])}>
                <option value="breakfast">朝食</option>
                <option value="lunch">昼食</option>
                <option value="dinner">夕食</option>
                <option value="snack">間食</option>
                <option value="other">その他</option>
              </select>
            </label>
            <label class={h.field}>
              <span>食事写真を選択</span>
              <input type="file" accept="image/*" disabled={busy()} onChange={(e) => void handlePhotoUpload(e)} />
            </label>
          </div>
        </section>

        <section class={h.card} aria-label="食事の手動記録">
          <h2 class={h.cardTitle}>食事の手動メモ</h2>
          <form class={h.formGrid} onSubmit={(e) => void submitManual(e)}>
            <label class={h.field}>
              <span>メニュー名</span>
              <input type="text" value={title()} required placeholder="例: 鮭定食" onInput={(e) => setTitle(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>エネルギー (kcal)</span>
              <input type="number" step="any" value={kcal()} onInput={(e) => setKcal(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>たんぱく質 (g)</span>
              <input type="number" step="any" value={protein()} onInput={(e) => setProtein(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>食塩相当量 (g)</span>
              <input type="number" step="any" value={salt()} onInput={(e) => setSalt(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>メモ</span>
              <input type="text" value={notes()} onInput={(e) => setNotes(e.currentTarget.value)} />
            </label>
            <button type="submit" disabled={busy()}>記録する</button>
          </form>
        </section>
      </div>

      <Show when={message()}>
        <p class={h.muted} role="status">{message()}</p>
      </Show>

      <section class={h.card} aria-label="食事記録一覧">
        <h2 class={h.cardTitle}>記録した食事</h2>
        <Show when={data()?.meals.length} fallback={<p class={h.muted}>まだ食事記録はありません。</p>}>
          <For each={data()?.meals ?? []}>
            {(meal) => (
              <article class={h.listItem}>
                <div class={h.between}>
                  <div class={h.row}>
                    <Show when={meal.has_photo}>
                      <img class={h.mealThumb} src={healthApi.mealPhotoUrl(meal.id)} alt={meal.title || '食事写真'} />
                    </Show>
                    <div>
                      <strong>{meal.title || '食事記録'}</strong>
                      <div class={h.row}>
                        <span class={h.badge}>{meal.eaten_date_jst} {SLOT_LABELS[meal.meal_slot]}</span>
                        <span class={meal.estimation_status === 'user_edited' ? `${h.badge} ${h.badgeAccent}` : h.badge}>
                          {meal.estimation_status === 'user_edited' ? '本人修正済み' : meal.estimation_status}
                        </span>
                      </div>
                      <p class={`${h.muted} ${h.num}`} style={{ margin: '4px 0 0' }}>
                        採用値: {meal.effective.calories_kcal ?? '-'} kcal / P {meal.effective.protein_g ?? '-'}g / 塩分 {meal.effective.salt_g ?? '-'}g
                        <Show when={meal.edited && meal.estimated.calories_kcal !== null}>
                          <span>（AI推定: {meal.estimated.calories_kcal} kcal）</span>
                        </Show>
                      </p>
                    </div>
                  </div>
                  <div class={h.row}>
                    <button type="button" onClick={() => startEdit(meal)}>栄養を修正</button>
                    <button type="button" class={h.dangerBtn} disabled={busy()} onClick={() => void removeMeal(meal.id)}>
                      削除
                    </button>
                  </div>
                </div>

                <Show when={editingId() === meal.id}>
                  <div class={h.formGrid}>
                    <label class={h.field}>
                      <span>エネルギー (kcal)</span>
                      <input type="number" step="any" value={editKcal()} onInput={(e) => setEditKcal(e.currentTarget.value)} />
                    </label>
                    <label class={h.field}>
                      <span>たんぱく質 (g)</span>
                      <input type="number" step="any" value={editProtein()} onInput={(e) => setEditProtein(e.currentTarget.value)} />
                    </label>
                    <label class={h.field}>
                      <span>食塩相当量 (g)</span>
                      <input type="number" step="any" value={editSalt()} onInput={(e) => setEditSalt(e.currentTarget.value)} />
                    </label>
                    <div class={h.row}>
                      <button type="button" disabled={busy()} onClick={() => void saveEdit(meal)}>保存</button>
                      <button type="button" onClick={() => setEditingId(null)}>キャンセル</button>
                    </div>
                  </div>
                </Show>
              </article>
            )}
          </For>
        </Show>
      </section>
    </>
  );
}
