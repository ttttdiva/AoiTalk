export type DisabledBy = 'provider' | 'model' | null;

export function modelLabel(label: string, disabledBy?: DisabledBy) {
  return disabledBy ? label + '（無効になっています）' : label;
}
