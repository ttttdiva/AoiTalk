import { createSignal } from 'solid-js';
import { usePeriodPreferences } from './periodPreferences';
import { addDays, monday, monthStart, shiftMonth, today, validDay, type Workspace } from './model';

export type Range = { from: string; to: string };
type Period = 'week'|'month'|'custom'|'today';
type View = 'summary'|'timeline'|'entries';
type Display = { view: View; period: Period; custom: Range; offset: number; frames: boolean };
type Saved = {
  active_view?: string; period?: string; custom_from?: string; custom_to?: string;
  week_offset?: number; show_schedule_frames?: boolean;
};

export function reportRange(state: Display, date = today()): Range {
  if (state.period === 'custom') return state.custom;
  if (state.period === 'today') return {from: date, to: date};
  if (state.period === 'month') {
    const first = monthStart(date);
    return {from:first,to:addDays(shiftMonth(first,1),-1)};
  }
  const first = addDays(monday(date),state.offset*7);
  return {from:first,to:addDays(first,6)};
}

function restore(saved?: Saved): Display {
  const period = saved?.period === 'this_month' ? 'month' :
    saved?.period === 'custom' && validDay(saved.custom_from) && validDay(saved.custom_to) ? 'custom' : 'week';
  const offset = saved?.week_offset;
  return {
    view: saved?.active_view === 'timeline' && period === 'week' ? 'timeline' : 'summary',
    period, frames:saved?.show_schedule_frames === true,
    custom: {from:validDay(saved?.custom_from) ? saved.custom_from : monday(today()),
      to:validDay(saved?.custom_to) ? saved.custom_to : addDays(monday(today()),6)},
    offset:typeof offset === 'number' && Number.isInteger(offset) && offset<=0 && validDay(addDays(monday(today()),offset*7)) ? offset : 0,
  };
}

export type ReportSelection = {display?:Display};

export function useReportView(ctx: () => Workspace, selection:ReportSelection) {
  let current = selection.display ?? restore();
  const [display,setDisplay] = createSignal(current);
  const {save,warning}=usePeriodPreferences<Saved>(ctx,'reports_view',saved=>{
    if (selection.display) return;
    current=restore(saved); setDisplay(current);
  });
  function change(update: Partial<Display>) {
    current = {...current,...update};
    selection.display = current;
    setDisplay(current);
    const {period,view,custom,offset,frames} = current;
    const range = period === 'today' ? reportRange(current) : custom;
    if (period === 'custom' && (!validDay(range.from) || !validDay(range.to) || range.from > range.to)) return;
    save({active_view:view === 'timeline' ? view : 'summary',
      period:period === 'week' ? 'this_week' : period === 'month' ? 'this_month' : 'custom',
      custom_from:range.from,custom_to:range.to,week_offset:offset,show_schedule_frames:frames});
  }
  return {display,change,warning};
}
