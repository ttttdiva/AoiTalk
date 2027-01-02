import { createSignal, For, onSettled, Show } from 'solid-js';
import { SingleDateField } from '../../../DateField';
import { healthApi, type CheckupHistoryResponse, type CheckupRecord } from './healthApi';
import { TrendSparkChart } from './HealthCharts';
import h from './Health.module.css';

export function CheckupsTab(props: { onRefresh: () => void }) {
  const [history, setHistory] = createSignal<CheckupHistoryResponse | null>(null);
  const [busy, setBusy] = createSignal(false);
  const [message, setMessage] = createSignal<string | null>(null);

  const [uploadDate, setUploadDate] = createSignal('');
  const [examDate, setExamDate] = createSignal(new Date().toISOString().slice(0, 10));
  const [examType, setExamType] = createSignal<CheckupRecord['exam_type']>('annual');
  const [facility, setFacility] = createSignal('');
  const [itemName, setItemName] = createSignal('LDLコレステロール');
  const [itemValue, setItemValue] = createSignal('');
  const [itemUnit, setItemUnit] = createSignal('mg/dL');
  const [refLow, setRefLow] = createSignal('60');
  const [refHigh, setRefHigh] = createSignal('119');

  async function loadHistory() {
    try {
      const res = await healthApi.checkupHistory();
      setHistory(res);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '健診履歴の読み込みに失敗しました。');
    }
  }

  onSettled(() => {
    void loadHistory();
  });

  async function handleFileUpload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    setBusy(true);
    setMessage(null);
    try {
      const res = await healthApi.uploadCheckup(file, uploadDate() || undefined);
      const notes: string[] = ['健診書類を取り込みました。'];
      if (res.fallback_reason) notes.push(`注記: ${res.fallback_reason}`);
      if (res.unread_pages.length > 0) notes.push(`未読ページ: ${res.unread_pages.join(', ')}`);
      setMessage(notes.join(' '));
      await loadHistory();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '書類の取り込みに失敗しました。');
    } finally {
      input.value = '';
      setBusy(false);
    }
  }

  async function submitManual(e: SubmitEvent) {
    e.preventDefault();
    if (!examDate() || !itemName().trim() || !itemValue().trim()) return;
    setBusy(true);
    setMessage(null);
    try {
      const numeric = Number(itemValue());
      await healthApi.createCheckup({
        exam_date: examDate(),
        exam_type: examType(),
        facility_name: facility().trim(),
        extraction_status: 'manual',
        items: [
          {
            raw_name: itemName().trim(),
            raw_value: itemValue().trim(),
            value_numeric: Number.isFinite(numeric) ? numeric : null,
            unit: itemUnit().trim(),
            ref_low: refLow() ? Number(refLow()) : null,
            ref_high: refHigh() ? Number(refHigh()) : null,
            confirmed: true,
          },
        ],
      });
      setItemValue('');
      setMessage('健診結果を手動登録しました。');
      await loadHistory();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '健診結果の登録に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function confirmAllItems(ck: CheckupRecord) {
    setBusy(true);
    setMessage(null);
    try {
      await healthApi.updateCheckup(ck.id, {
        extraction_status: 'verified',
        items: ck.items.map((it) => ({
          id: it.id,
          raw_name: it.raw_name,
          item_key: it.item_key,
          category: it.category,
          raw_value: it.raw_value,
          value_numeric: it.value_numeric,
          unit: it.unit,
          ref_low: it.ref_low,
          ref_high: it.ref_high,
          ref_text: it.ref_text,
          printed_flag: it.printed_flag,
          confirmed: true,
        })),
      });
      setMessage(`${ck.exam_date} の全項目を確認済みにしました。経年推移に反映されます。`);
      await loadHistory();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '確認済みの更新に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  async function removeCheckup(id: string) {
    setBusy(true);
    setMessage(null);
    try {
      await healthApi.deleteCheckup(id);
      setMessage('健診記録を削除しました。');
      await loadHistory();
      props.onRefresh();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '削除に失敗しました。');
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div class={h.grid2}>
        <section class={h.card} aria-label="健診書類の写真・PDFアップロード">
          <h2 class={h.cardTitle}>健診・検査書類の取り込み（写真 / PDF）</h2>
          <p class={h.muted}>
            OCR結果は未確認（要確認）状態で保存されます。確認済みにすると経年トレンドに反映されます。
          </p>
          <div class={h.formGrid}>
            <label class={h.field}>
              <span>受診日（任意・未入力なら自動抽出）</span>
              <SingleDateField label="受診日" value={uploadDate()} onChange={setUploadDate} />
            </label>
            <label class={h.field}>
              <span>画像またはPDFを選択</span>
              <input
                type="file"
                accept="image/*,application/pdf"
                disabled={busy()}
                onChange={(e) => void handleFileUpload(e)}
              />
            </label>
          </div>
        </section>

        <section class={h.card} aria-label="健診結果の手動登録">
          <h2 class={h.cardTitle}>検査項目の手動登録</h2>
          <form class={h.formGrid} onSubmit={(e) => void submitManual(e)}>
            <label class={h.field}>
              <span>受診日</span>
              <SingleDateField label="受診日" value={examDate()} required onChange={setExamDate} />
            </label>
            <label class={h.field}>
              <span>種別</span>
              <select value={examType()} onChange={(e) => setExamType(e.currentTarget.value as CheckupRecord['exam_type'])}>
                <option value="annual">定期健診</option>
                <option value="recheck">再検査</option>
                <option value="hospital">医療機関受診</option>
                <option value="blood_test">血液検査</option>
                <option value="other">その他</option>
              </select>
            </label>
            <label class={h.field}>
              <span>医療機関名</span>
              <input type="text" value={facility()} placeholder="例: ○○クリニック" onInput={(e) => setFacility(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>項目名</span>
              <input type="text" value={itemName()} required onInput={(e) => setItemName(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>測定値</span>
              <input type="text" value={itemValue()} required placeholder="例: 128" onInput={(e) => setItemValue(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>単位</span>
              <input type="text" value={itemUnit()} onInput={(e) => setItemUnit(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>基準下限</span>
              <input type="number" step="any" value={refLow()} onInput={(e) => setRefLow(e.currentTarget.value)} />
            </label>
            <label class={h.field}>
              <span>基準上限</span>
              <input type="number" step="any" value={refHigh()} onInput={(e) => setRefHigh(e.currentTarget.value)} />
            </label>
            <button type="submit" disabled={busy()}>登録する</button>
          </form>
        </section>
      </div>

      <Show when={message()}>
        <p class={h.muted} role="status">{message()}</p>
      </Show>

      <Show when={history()}>
        {(hist) => (
          <>
            <section class={h.card} aria-label="健診項目の経年トレンド">
              <div class={h.cardHeader}>
                <h2 class={h.cardTitle}>経年推移グラフ（確認済み項目）</h2>
                <Show when={hist().excluded_unconfirmed_checkups > 0}>
                  <span class={h.badge}>
                    未確認のため推移から除外中: {hist().excluded_unconfirmed_checkups}件
                  </span>
                </Show>
              </div>
              <Show
                when={hist().series.length > 0}
                fallback={<p class={h.muted}>確認済みの検査項目が登録されると経年推移が表示されます。</p>}
              >
                <div class={h.grid2}>
                  <For each={hist().series}>
                    {(series) => (
                      <div class={h.kpiCard}>
                        <TrendSparkChart series={series} />
                      </div>
                    )}
                  </For>
                </div>
              </Show>
            </section>

            <section class={h.card} aria-label="健診記録一覧">
              <h2 class={h.cardTitle}>健診・検査記録一覧</h2>
              <Show when={hist().checkups.length > 0} fallback={<p class={h.muted}>記録はまだありません。</p>}>
                <For each={hist().checkups}>
                  {(ck) => (
                    <article class={h.listItem}>
                      <div class={h.between}>
                        <div class={h.row}>
                          <strong>{ck.exam_date}</strong>
                          <span>{ck.facility_name || ck.exam_type}</span>
                          <span class={ck.unconfirmed_count > 0 ? `${h.badge} ${h.badgeDanger}` : `${h.badge} ${h.badgeAccent}`}>
                            {ck.extraction_status}
                          </span>
                          <Show when={ck.abnormal_count > 0}>
                            <span class={`${h.badge} ${h.badgeDanger}`}>要注意 {ck.abnormal_count}件</span>
                          </Show>
                        </div>
                        <div class={h.row}>
                          <Show when={ck.unconfirmed_count > 0}>
                            <button type="button" disabled={busy()} onClick={() => void confirmAllItems(ck)}>
                              全項目を確認済みにする
                            </button>
                          </Show>
                          <button type="button" class={h.dangerBtn} disabled={busy()} onClick={() => void removeCheckup(ck.id)}>
                            削除
                          </button>
                        </div>
                      </div>
                      <Show when={ck.items.length > 0}>
                        <div class={h.tableWrap}>
                          <table class={h.table}>
                            <thead>
                              <tr>
                                <th>項目</th>
                                <th>結果</th>
                                <th>基準範囲</th>
                                <th>判定</th>
                                <th>確認</th>
                              </tr>
                            </thead>
                            <tbody>
                              <For each={ck.items}>
                                {(it) => (
                                  <tr>
                                    <td>{it.raw_name}</td>
                                    <td>{it.raw_value} {it.unit}</td>
                                    <td>{it.ref_text || (it.ref_low !== null || it.ref_high !== null ? `${it.ref_low ?? ''}〜${it.ref_high ?? ''}` : '-')}</td>
                                    <td>{it.computed_flag}</td>
                                    <td>{it.confirmed ? '確認済み' : '要確認'}</td>
                                  </tr>
                                )}
                              </For>
                            </tbody>
                          </table>
                        </div>
                      </Show>
                    </article>
                  )}
                </For>
              </Show>
            </section>
          </>
        )}
      </Show>
    </>
  );
}
