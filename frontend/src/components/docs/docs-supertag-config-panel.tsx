"use client";

import { AppSelect } from "@/components/ui/app-select";
import { Checkbox } from "@/components/ui/checkbox";

import {
  Input,
} from "@/components/ui/input";
import {
  docsFieldType,
  fieldOptions,
  tagColorStyle,
} from "./docs-utils";
import {
  readConfigRecord,
  tagIdsFromRelatedConfig,
} from "./docs-workspace-shared";
import type {
  DocsField,
  DocsSupertag,
} from "./types";
import {
  FieldCreator,
} from "./docs-field-creator";
import {
  TemplateOutlineEditor,
} from "./docs-template-outline-editor";

// Supertag の設定パネル（色・説明・テンプレート・フィールド・完了状態マッピング・詳細設定）。
export function SupertagConfigPanel({
  tag,
  tags,
  fields,
  onCreateField,
  onUpdateSupertag,
  onUpdateField,
  readOnly = false,
}: {
  tag: DocsSupertag;
  tags: DocsSupertag[];
  fields: DocsField[];
  onCreateField: (tagId: string, name: string, fieldType: string) => void;
  onUpdateSupertag: (tagId: string, patch: Partial<Pick<DocsSupertag, "name" | "description" | "color" | "icon" | "template_json" | "config_json" | "title_template" | "ai_instructions" | "parent_supertag_id">>) => void;
  onUpdateField: (fieldId: string, patch: Partial<Pick<DocsField, "name" | "field_type" | "required" | "options_json" | "sort_order">> & { default_value_json?: unknown }) => void;
  readOnly?: boolean;
}) {
  const config = readConfigRecord(tag.config_json);
  const optionsFields = fields.filter((field) => docsFieldType(field) === "options");
  const doneMapping = readConfigRecord(config.done_state_mapping ?? config.doneStateMapping);
  const selectedDoneField = fields.find((field) => field.id === doneMapping.field_id) ?? optionsFields[0] ?? null;
  const doneValue = typeof doneMapping.done_value === "string"
    ? doneMapping.done_value
    : typeof doneMapping.checked_value === "string"
      ? doneMapping.checked_value
      : "";
  const relatedTagId = tagIdsFromRelatedConfig(tag)[0] ?? "";

  const updateConfig = (patch: Record<string, unknown>) => {
    if (readOnly) return;
    onUpdateSupertag(tag.id, { config_json: { ...config, ...patch } });
  };

  return (
    <div className="min-w-0 space-y-4 text-sm">
      <section className="space-y-2">
        <div className="flex items-center gap-2">
          <span className="rounded border px-2 py-1 text-xs" style={tagColorStyle(tag.color)}>#{tag.name}</span>
          <Input defaultValue={tag.color ?? ""} onBlur={(event) => onUpdateSupertag(tag.id, { color: event.target.value })} className="h-8 min-w-0 flex-1" aria-label="タグの色" placeholder="タグの色" disabled={readOnly} />
        </div>
        <Input defaultValue={tag.description ?? ""} onBlur={(event) => onUpdateSupertag(tag.id, { description: event.target.value })} className="h-8" aria-label="タグの説明" placeholder="タグの説明" disabled={readOnly} />
      </section>

      <section className="space-y-2">
        <h3 className="text-sm font-semibold">フィールド <span className="text-xs font-normal text-muted-foreground">({fields.length})</span></h3>
        <div className="space-y-2">
          {fields.map((field) => (
            <div key={field.id} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-md border border-border bg-card p-2">
              <Input defaultValue={field.name} onBlur={(event) => onUpdateField(field.id, { name: event.target.value })} className="h-8 min-w-0 rounded border bg-background px-2" aria-label="フィールド名" disabled={readOnly} />
              <AppSelect
                defaultValue={docsFieldType(field)}
                onChange={(event) => onUpdateField(field.id, { field_type: event.target.value })}
                className="h-8 min-w-0 rounded border bg-background px-2 text-xs" aria-label="フィールドの型"
                disabled={readOnly}
              >
                {["text", "long_text", "options", "date", "checkbox", "reference", "number", "url", "email", "user"].map((type) => (
                  <option key={type} value={type}>{type}</option>
                ))}
              </AppSelect>
              <label className="flex items-center gap-1 text-[11px] text-muted-foreground">
                <Checkbox defaultChecked={field.required} onCheckedChange={(checked) => onUpdateField(field.id, { required: checked === true })} disabled={readOnly} />
                req
              </label>
              {docsFieldType(field) === "options" ? (
                <input
                  defaultValue={fieldOptions(field).join(", ")}
                  onBlur={(event) => onUpdateField(field.id, { options_json: { values: event.target.value.split(",").map((item) => item.trim()).filter(Boolean) } })}
                  className="col-span-2 h-8 rounded border bg-background px-2 text-xs outline-none focus:ring-2 focus:ring-ring"
                  placeholder="options"
                  disabled={readOnly}
                />
              ) : null}
            </div>
          ))}
        </div>
        {!readOnly ? <FieldCreator tagId={tag.id} onCreateField={onCreateField} /> : null}
      </section>

      <details className="rounded-md border border-border px-3 py-2">
        <summary className="cursor-pointer text-sm font-medium">コンテンツテンプレート</summary>
        <div className="mt-2">
        <TemplateOutlineEditor
          value={tag.template_json ?? {}}
          onSave={(templateJson) => {
            if (!readOnly) onUpdateSupertag(tag.id, { template_json: templateJson });
          }}
        />
      </div>
      </details>

      <section className="space-y-2 border-t pt-3">
        <label className="flex items-center justify-between gap-2 text-xs">
          <span>チェックボックスを表示</span>
          <Checkbox defaultChecked={config.show_checkbox === true} onCheckedChange={(checked) => updateConfig({ show_checkbox: checked === true })} disabled={readOnly} />
        </label>
        <div className="grid grid-cols-[1fr_1fr] gap-2">
          <AppSelect
            value={selectedDoneField?.id ?? ""}
            onChange={(event) => updateConfig({ done_state_mapping: { ...doneMapping, field_id: event.target.value } })}
            className="h-8 rounded border bg-background px-2 text-xs"
            disabled={readOnly}
          >
            <option value="">完了判定フィールド</option>
            {optionsFields.map((field) => <option key={field.id} value={field.id}>{field.name}</option>)}
          </AppSelect>
          <AppSelect
            value={doneValue}
            onChange={(event) => updateConfig({ done_state_mapping: { ...doneMapping, done_value: event.target.value, field_id: selectedDoneField?.id ?? "" } })}
            className="h-8 rounded border bg-background px-2 text-xs"
            disabled={readOnly}
          >
            <option value="">完了値</option>
            {(selectedDoneField ? fieldOptions(selectedDoneField) : []).map((value) => <option key={value} value={value}>{value}</option>)}
          </AppSelect>
        </div>
      </section>

      <details className="space-y-2 rounded-md border border-border px-3 py-2">
        <summary className="cursor-pointer text-sm font-medium">詳細設定</summary>
        <label className="flex items-center justify-between gap-2 text-xs">
          <span>クリップ取り込み</span>
          <AppSelect
            value={config.clip_eligible === true ? "included" : config.clip_eligible === false ? "excluded" : "auto"}
            onChange={(event) => {
              if (readOnly) return;
              const next = { ...config };
              if (event.target.value === "auto") delete next.clip_eligible;
              else next.clip_eligible = event.target.value === "included";
              onUpdateSupertag(tag.id, { config_json: next });
            }}
            className="h-8 rounded border bg-background px-2 text-xs"
            disabled={readOnly}
          >
            <option value="auto">自動</option>
            <option value="included">対象</option>
            <option value="excluded">対象外</option>
          </AppSelect>
        </label>
        <Input defaultValue={tag.title_template ?? ""} onBlur={(event) => onUpdateSupertag(tag.id, { title_template: event.target.value })} className="h-8" aria-label="タイトル式" placeholder="タイトル式" disabled={readOnly} />
        <AppSelect
          value={typeof config.default_child_supertag_id === "string" ? config.default_child_supertag_id : ""}
          onChange={(event) => updateConfig({ default_child_supertag_id: event.target.value || null })}
          className="h-8 w-full rounded border bg-background px-2 text-xs"
          disabled={readOnly}
        >
          <option value="">既定の子Supertag</option>
          {tags.map((item) => <option key={item.id} value={item.id}>#{item.name}</option>)}
        </AppSelect>
        <AppSelect
          value={relatedTagId}
          onChange={(event) => updateConfig({
            related_content: event.target.value
              ? { query: { and: [{ tag: event.target.value, include_descendants: true }] } }
              : null,
          })}
          className="h-8 w-full rounded border bg-background px-2 text-xs"
          disabled={readOnly}
        >
          <option value="">関連コンテンツのタグ</option>
          {tags.map((item) => <option key={item.id} value={item.id}>#{item.name}</option>)}
        </AppSelect>
      </details>
    </div>
  );
}
