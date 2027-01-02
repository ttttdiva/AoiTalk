import { createMemo, createSignal, For } from 'solid-js';
import { addDays, monday, monthStart, scheduleDisplay, shiftMonth, today } from './model';
import { japaneseHoliday } from './japaneseHolidays';
import css from './CalendarWeek.module.css';

export function CalendarPicker(props:{day:string; startMonday:boolean; choose:(date:string)=>void}) {
  const [cursor,setCursor]=createSignal(()=>props.day);
  const first=createMemo(()=>{
    const date=monthStart(cursor());
    return props.startMonday?monday(date):addDays(date,-new Date(date+'T12:00').getDay());
  });
  const days=createMemo(()=>Array.from({length:42},(_,n)=>addDays(first(),n)));
  return <div class={css.mini}>
    <div>
      <button aria-label="表示設定の前月" onClick={()=>setCursor(shiftMonth(cursor(),-1))}>‹</button>
      <strong>{cursor().slice(0,4)}年{Number(cursor().slice(5,7))}月</strong>
      <button aria-label="表示設定の翌月" onClick={()=>setCursor(shiftMonth(cursor(),1))}>›</button>
    </div>
    <div role="group" aria-label="月から日付を選択">
      <For each={Array.from(props.startMonday?'月火水木金土日':'日月火水木金土')}>{day=><span>{day}</span>}</For>
      <For each={days()}>{date=>{
        const holiday = japaneseHoliday(date);
        return <button aria-label={'表示日を'+scheduleDisplay(date, true)+(holiday ? '（'+holiday+'）' : '')+'に変更'}
          data-holiday={holiday ? 'yes' : undefined} title={holiday}
          data-other={date.slice(0,7)!==cursor().slice(0,7)?'yes':undefined}
          aria-current={date===today()?'date':undefined}
          aria-pressed={date===props.day?'true':'false'}
          onClick={()=>props.choose(date)}>{Number(date.slice(8))}</button>;
      }}</For>
    </div>
  </div>;
}
