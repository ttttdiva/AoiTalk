"use client";

import { AppSelect } from "@/components/ui/app-select";

import { useEffect, useState } from "react";
import { Hash, Images, Music2, Plus, Table2, Users, Wallet } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { withBasePath } from "@/lib/base-path";
import type { components, paths } from "@/lib/api-types.gen";
import { tagColorStyle } from "./docs-utils";
import type {
  DocsField,
  DocsFieldValue,
  DocsNode,
  DocsProject,
  DocsSavedView,
  DocsState,
  DocsSupertag,
} from "./types";
import {
  normalizeSearchQuery,
  readConfigRecord,
  type DocsApiFetch,
  type SearchSort,
  type SearchView,
} from "./docs-workspace-shared";
import { PhotoLibrary } from "./docs-album";
import { SearchNodeResults } from "./docs-search-panels";
import { SupertagContacts } from "./docs-supertag-contacts";
import { SupertagMusic } from "./docs-supertag-music";
import { SupertagLedger } from "./docs-supertag-ledger";
import { ApplicationPortRegistry, registryRootId } from "./docs-application-port-registry";
import { GenericSupertagDashboard } from "./supertag-views/generic-supertag-dashboard";

const CATALOG_PATH = "/api/docs/supertag-apps" satisfies keyof paths;

export function SupertagPage({
  apiFetch,
  tag,
  catalogue = false,
  definitionMode = "label",
  onOpenDefinitions,
  onOpenRoster,
  activeViewId: controlledActiveViewId,
  onActiveViewChange,
  tagFilter: controlledTagFilter,
  onTagFilterChange,
  tags,
  views,
  nodes,
  nodeSupertags,
  fields,
  fieldValues,
  projects,
  fieldsByTag,
  allSupertagFields,
  onDocument,
  onOpenTag,
  onOpenNode,
  onCreateTaggedNode,
  onCreateTableRow,
  onCreateTable,
  onFieldValuesChanged,
  onCreateView,
  onUpdateView,
  readOnly = false,
}: {
  apiFetch: DocsApiFetch;
  tag: DocsSupertag | null;
  catalogue?: boolean;
  definitionMode?: "label" | "record";
  onOpenDefinitions?: (mode: "label" | "record") => void;
  onOpenRoster?: () => void;
  activeViewId?: string | null;
  onActiveViewChange?: (viewId: string | null) => void;
  tagFilter?: string;
  onTagFilterChange?: (value: string) => void;
  tags: DocsSupertag[];
  views: DocsSavedView[];
  nodes: DocsNode[];
  nodeSupertags: DocsState["node_supertags"];
  fields: DocsField[];
  fieldValues: DocsFieldValue[];
  projects: DocsProject[];
  fieldsByTag: Map<string, DocsField[]>;
  allSupertagFields: DocsState["supertag_fields"];
  onDocument: () => void;
  onOpenTag: (tagId: string) => void;
  onOpenNode: (nodeId: string) => void;
  onCreateTaggedNode: (tag: DocsSupertag, title?: string) => Promise<DocsNode>;
  onCreateTableRow: (tag: DocsSupertag) => Promise<DocsNode>;
  onCreateTable: (name: string) => Promise<DocsSupertag>;
  onFieldValuesChanged: (nodeId: string, fieldId: string, fieldValues: DocsFieldValue[]) => void;
  onCreateView: (tag: DocsSupertag, draft: Pick<DocsSavedView, "name" | "layout" | "config_json">) => Promise<DocsSavedView>;
  onUpdateView: (viewId: string, patch: Partial<Pick<DocsSavedView, "name" | "layout" | "config_json" | "sort_order">>) => Promise<DocsSavedView>;
  /** Definition mutations are restricted to the actor's library. */
  readOnly?: boolean;
}) {
  const savedViews = tag ? views.filter((view) => view.supertag_id === tag.id).sort((a, b) => a.sort_order - b.sort_order) : [];
  const configuredLayout = readConfigRecord(tag?.config_json).default_layout;
  const defaultLayout: SearchView = configuredLayout === "dashboard" ? "dashboard" : configuredLayout === "timeline" ? "timeline" : configuredLayout === "cards" ? "cards" : configuredLayout === "table" || tag?.base_type === "record" ? "table" : "list";
  const defaultLayouts: SearchView[] = [defaultLayout, ...(["list", "table", "board", "calendar", "cards", "dashboard", "timeline"] as SearchView[]).filter((layout) => layout !== defaultLayout)];
  const defaultViews: DocsSavedView[] = tag
    ? defaultLayouts.map((layout, sortOrder) => ({
        id: `${tag.id}:${layout}`,
        docs_library_id: tag.docs_library_id,
        supertag_id: tag.id,
        name: layout === "list" ? tag.name : `${tag.name} ${layout}`,
        layout,
        config_json: {},
        sort_order: sortOrder,
        created_at: null,
        updated_at: null,
      }))
    : [];
  const viewList = savedViews.length > 0 ? savedViews : defaultViews;
  const [app, setApp] = useState<"photo" | "music" | "contact" | "ledger" | null>(null);

  const definitionTab = definitionMode;
  const [apps, setApps] = useState<components["schemas"]["SupertagAppSummary"][]>([]);
  const [appsError, setAppsError] = useState("");
  useEffect(() => {
    if (!catalogue) return;
    const controller = new AbortController();
    fetch(withBasePath(`/api/python-proxy${CATALOG_PATH}`), { credentials: "include", cache: "no-store", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error(`カタログを読み込めませんでした (${response.status})`);
        return response.json() as Promise<components["schemas"]["SupertagAppCatalog"]>;
      })
      .then((data) => {
        if (!Array.isArray(data.apps)) throw new Error("カタログの応答が不正です");
        setApps(data.apps);
      })
      .catch((error: unknown) => { if (!controller.signal.aborted) setAppsError(error instanceof Error ? error.message : "カタログを読み込めませんでした"); });
    return () => controller.abort();
  }, [catalogue]);
  const [localActiveViewId, setLocalActiveViewId] = useState<string | null>(null);
  const [localTagFilter, setLocalTagFilter] = useState("");
  const activeViewId = controlledActiveViewId === undefined ? localActiveViewId : controlledActiveViewId;
  const tagFilter = controlledTagFilter ?? localTagFilter;
  const changeActiveView = (viewId: string | null) => {
    if (onActiveViewChange) onActiveViewChange(viewId);
    else setLocalActiveViewId(viewId);
  };
  const changeTagFilter = (value: string) => {
    if (onTagFilterChange) onTagFilterChange(value);
    else setLocalTagFilter(value);
  };
  const [showAddView, setShowAddView] = useState(false);
  const [addViewTagId, setAddViewTagId] = useState(tag?.id);
  if (addViewTagId !== tag?.id) {
    setAddViewTagId(tag?.id);
    setShowAddView(false);
  }
  const [newViewName, setNewViewName] = useState("");
  const [newViewLayout, setNewViewLayout] = useState<SearchView>("list");
  const [newViewQueryText, setNewViewQueryText] = useState("");
  const [showCreateTable, setShowCreateTable] = useState(false);
  const [newTableName, setNewTableName] = useState("");
  const [creatingTable, setCreatingTable] = useState(false);
  const [creatingTaggedNode, setCreatingTaggedNode] = useState(false);
  const activeView = viewList.find((view) => view.id === activeViewId) ?? viewList[0] ?? null;
  const activeViewIsSaved = !!activeView && !activeView.id.includes(":");

  const createTaggedNode = async () => {
    if (!tag || creatingTaggedNode) return;
    setCreatingTaggedNode(true);
    try {
      await onCreateTaggedNode(tag);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "ノードの作成に失敗しました");
    } finally {
      setCreatingTaggedNode(false);
    }
  };

  if (catalogue && !tag) {
    const albumTag = tags.find((item) => item.system_key === "album");
    const camera = nodes.find((node) => node.docs_library_id === albumTag?.docs_library_id && node.system_key?.startsWith("docs_album_import:camera") && !node.archived_at && nodeSupertags.some((link) => link.node_id === node.id && link.supertag_id === albumTag?.id));
    if (app === "photo") return <div className="flex min-h-0 min-w-0 flex-1 flex-col"><div className="border-b px-4 py-1"><Button size="sm" variant="ghost" onClick={() => setApp(null)}>戻る</Button></div><PhotoLibrary tagId={albumTag?.id} cameraId={camera?.id} canUpload={!!camera && camera.permission !== "read"} readOnly={readOnly || !albumTag} onOpenNode={onOpenNode} onCreate={(title) => albumTag ? onCreateTaggedNode(albumTag, title) : Promise.reject(new Error("アルバムの設定がありません"))} /></div>;
    return (
      <section className="min-w-0 flex-1 overflow-auto px-6 py-5" data-docs-history-main-scroll="main">
        <div className="mx-auto max-w-5xl space-y-4">
          <div className="flex items-center gap-3">
            {app ? <Button type="button" variant="ghost" size="sm" onClick={() => setApp(null)}>戻る</Button> : null}
            <h1 className="text-xl font-semibold">{app ? apps.find((item) => item.id === app)?.name : "スーパータグ"}</h1>
          </div>
          {!app ? <>
            {appsError ? <p role="alert" className="text-sm text-destructive">{appsError}</p> : null}
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{apps.map((item) => {
              const meta = item.id === "photo"
                ? { icon: Images, color: "#0e7490", desc: "アルバムと写真・動画の管理" }
                : item.id === "music"
                  ? { icon: Music2, color: "#8b5cf6", desc: "保存した曲とプレイリスト" }
                  : item.id === "contact"
                    ? { icon: Users, color: "#ec4899", desc: "知人・アカウント・交流履歴" }
                    : { icon: Wallet, color: "#10b981", desc: "月次集計・予算・支出カレンダー" };
              const Icon = meta.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setApp(item.id)}
                  className="group relative overflow-hidden rounded-2xl border border-border/70 bg-card/95 p-4 text-left shadow-xs transition-all hover:-translate-y-0.5 hover:border-border hover:shadow-md"
                >
                  <span aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 h-1" style={{ backgroundColor: meta.color }} />
                  <div className="flex items-center gap-3">
                    <span className="grid size-10 shrink-0 place-items-center rounded-xl" style={{ backgroundColor: `${meta.color}1f`, color: meta.color }}>
                      <Icon className="size-5" />
                    </span>
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-foreground">{item.name}</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">{meta.desc}</div>
                    </div>
                  </div>
                </button>
              );
            })}</div>
            <div className="flex gap-2"><Button type="button" size="sm" variant="ghost" onClick={() => onOpenDefinitions?.("label")}>タグ</Button><Button type="button" size="sm" variant="ghost" onClick={() => onOpenDefinitions?.("record")}>レコード設定</Button></div>
          </> : null}
          {app === "contact" ? <><SupertagContacts onOpenNode={onOpenNode} />{onOpenRoster ? <Button type="button" size="sm" variant="outline" onClick={onOpenRoster}>活動アカウント名簿</Button> : null}</> : null}
          {app === "music" ? <SupertagMusic onOpenNode={onOpenNode} /> : null}
          {app === "ledger" ? <SupertagLedger nodes={nodes} readOnly={readOnly} onOpenNode={onOpenNode} onUpdateAccentColor={async (supertagId, hex) => { await apiFetch(`/api/docs/supertags/${supertagId}`, { method: "PATCH", body: JSON.stringify({ color: hex, config_json: { accent_color: hex } }) }); }} /> : null}
        </div>
      </section>
    );
  }
  if (!tag) {
    const normalizedTagFilter = tagFilter.trim().toLowerCase();
    const tabTags = tags.filter((item) => {
      const isRecord = item.definition_role ? item.definition_role !== "label" : item.base_type === "record";
      return definitionTab === "record" ? isRecord : !isRecord;
    });
    const filteredTags = tabTags.filter((item) => item.name.toLowerCase().includes(normalizedTagFilter));
    const submitTable = async () => {
      const name = newTableName.trim();
      if (readOnly || !name || creatingTable) return;
      setCreatingTable(true);
      try {
        await onCreateTable(name);
        setNewTableName("");
        setShowCreateTable(false);
      } catch (error) {
        toast.error(error instanceof Error ? error.message : "テーブルの作成に失敗しました");
      } finally {
        setCreatingTable(false);
      }
    };
    return (
      <section className="min-w-0 flex-1 overflow-auto px-6 py-8" data-docs-history-main-scroll="main">
        <div className="mx-auto w-full max-w-3xl">
          <div className="mb-4 flex items-center justify-between gap-3">
            <h1 className="text-2xl font-semibold">タグ・レコード設定</h1>
            {!readOnly && definitionTab === "record" ? (
              <Button type="button" size="sm" onClick={() => setShowCreateTable((current) => !current)}>
                <Table2 className="size-4" />
                新規テーブル
              </Button>
            ) : null}
          </div>
          <div className="mb-4 flex gap-2 border-b pb-2">
            <Button type="button" size="sm" variant={definitionTab === "label" ? "secondary" : "ghost"} onClick={() => onOpenDefinitions?.("label")}>タグ</Button>
            <Button type="button" size="sm" variant={definitionTab === "record" ? "secondary" : "ghost"} onClick={() => onOpenDefinitions?.("record")}>レコード設定</Button>
          </div>
          {showCreateTable && !readOnly && definitionTab === "record" ? (
            <div className="mb-4 flex gap-2 rounded border bg-muted/20 p-3">
              <Input
                value={newTableName}
                onChange={(event) => setNewTableName(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") void submitTable();
                }}
                placeholder="例: 申請台帳"
                autoFocus
                disabled={readOnly}
              />
              <Button type="button" onClick={() => void submitTable()} disabled={readOnly || !newTableName.trim() || creatingTable}>
                {creatingTable ? "作成中" : "作成"}
              </Button>
            </div>
          ) : null}
          <div className="mb-6 flex items-center gap-2">
            <Input
              className="h-9"
              placeholder="Filter tags"
              aria-label="タグを検索"
              value={tagFilter}
              onChange={(event) => changeTagFilter(event.target.value)}
            />
            {tagFilter ? (
              <Button type="button" variant="ghost" aria-label="タグ検索をクリア" onClick={() => changeTagFilter("")}>
                クリア
              </Button>
            ) : null}
          </div>
          {filteredTags.length === 0 ? (
            <div role="status" className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">
              {definitionTab === "record"
                ? (tabTags.length === 0 ? "レコード設定はまだありません" : "一致する項目はありません")
                : (tabTags.length === 0 ? "タグはまだありません" : "一致するタグはありません")}
            </div>
          ) : null}
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {filteredTags.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => onOpenTag(item.id)}
                className="min-h-20 rounded-md border p-3 text-left hover:bg-accent"
                style={{ backgroundColor: item.color ? `${item.color}33` : undefined, borderColor: item.color ?? undefined }}
              >
                <div className="font-medium">{item.name}</div>
                <Hash className="mt-6 size-4" style={tagColorStyle(item.color)} />
              </button>
            ))}
          </div>
        </div>
      </section>
    );
  }

  const portRegistryRoot = registryRootId(tag);
  if (portRegistryRoot) {
    return <ApplicationPortRegistry key={portRegistryRoot} apiFetch={apiFetch} rootId={portRegistryRoot} tag={tag} fields={fieldsByTag.get(tag.id) ?? []} onOpenNode={onOpenNode} onShowOutline={() => onOpenNode(portRegistryRoot)} outlineLabel="台帳ページ" />;
  }

  if (tag.system_key === "ledger_entry") {
    return (
      <section className="min-w-0 flex-1 overflow-auto px-6 py-5" data-docs-history-main-scroll="main">
        <div className="mx-auto max-w-5xl space-y-4">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Button type="button" variant="ghost" size="sm" onClick={onDocument}>戻る</Button>
              <h1 className="text-2xl font-semibold">{tag.name}</h1>
            </div>
          </div>
          <SupertagLedger
            nodes={nodes}
            readOnly={readOnly}
            onOpenNode={onOpenNode}
            onUpdateAccentColor={async (supertagId, hex) => {
              await apiFetch(`/api/docs/supertags/${supertagId}`, {
                method: "PATCH",
                body: JSON.stringify({ color: hex, config_json: { ...readConfigRecord(tag.config_json), accent_color: hex } }),
              });
            }}
          />
        </div>
      </section>
    );
  }

  if (tag.system_key === "album") {
    const camera = nodes.find((node) => node.docs_library_id === tag.docs_library_id && node.system_key?.startsWith("docs_album_import:camera") && !node.archived_at && nodeSupertags.some((link) => link.node_id === node.id && link.supertag_id === tag.id));
    return <div className="flex min-h-0 min-w-0 flex-1 flex-col"><div className="border-b px-4 py-1"><Button size="sm" variant="ghost" onClick={onDocument}>戻る</Button></div><PhotoLibrary tagId={tag.id} cameraId={camera?.id} canUpload={!!camera && camera.permission !== "read"} readOnly={readOnly} onOpenNode={onOpenNode} onCreate={(title) => onCreateTaggedNode(tag, title)} /></div>;
  }

  const layout = activeView?.layout === "board" || activeView?.layout === "calendar" || activeView?.layout === "table" || activeView?.layout === "cards" || activeView?.layout === "dashboard" || activeView?.layout === "timeline" || activeView?.layout === "gallery"
    ? activeView.layout as SearchView
    : "list";
  const query = normalizeSearchQuery(
    readConfigRecord(activeView?.config_json).query ?? { and: [{ tag: tag.id, include_descendants: true }], limit: 200 },
  );
  const defaultNewViewQuery = {
    query: { and: [{ tag: tag.id, include_descendants: true }], limit: 200 },
  };
  const persistActiveViewQuery = (nextQuery: Record<string, unknown>) => {
    if (readOnly || !activeViewIsSaved || !activeView) return;
    void onUpdateView(activeView.id, {
      config_json: {
        ...readConfigRecord(activeView.config_json),
        query: normalizeSearchQuery(nextQuery),
      },
    });
  };
  const persistActiveViewSort = (sort: SearchSort) => {
    if (readOnly) return;
    const nextQuery = normalizeSearchQuery(query);
    if (sort) {
      nextQuery.sort = sort;
    } else {
      delete nextQuery.sort;
    }
    persistActiveViewQuery(nextQuery);
  };
  const persistActiveViewLayout = (view: SearchView) => {
    if (readOnly) {
      changeActiveView(viewList.find((item) => item.layout === view)?.id ?? activeView?.id ?? null);
      return;
    }
    if (activeViewIsSaved && activeView) {
      void onUpdateView(activeView.id, { layout: view });
      return;
    }
    changeActiveView(viewList.find((item) => item.layout === view)?.id ?? activeView?.id ?? null);
  };
  const beginAddView = () => {
    setNewViewName(`${tag.name} custom view`);
    setNewViewLayout("list");
    setNewViewQueryText(JSON.stringify(defaultNewViewQuery, null, 2));
    setShowAddView(true);
  };
  const submitAddView = () => {
    if (readOnly) return;
    const name = newViewName.trim();
    if (!name) {
      toast.error("ビュー名を入力してください");
      return;
    }
    let configJson: Record<string, unknown>;
    try {
      const parsed = JSON.parse(newViewQueryText);
      configJson = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed as Record<string, unknown> : {};
      const queryConfig = normalizeSearchQuery(configJson.query);
      if (Object.prototype.hasOwnProperty.call(configJson, "query") || Object.keys(queryConfig).length > 0) {
        configJson = { ...configJson, query: queryConfig };
      }
    } catch {
      toast.error("AST JSONを確認してください");
      return;
    }
    void onCreateView(tag, { name, layout: newViewLayout, config_json: configJson }).then((view) => {
      changeActiveView(view.id);
      setShowAddView(false);
    });
  };
  const searchNode: DocsNode = {
    id: `${tag.id}:${layout}:search`,
    docs_library_id: tag.docs_library_id,
    parent_id: null,
    root_page_id: null,
    project_id: null,
    system_key: null,
    title: `List of ${tag.name}`,
    aliases: [],
    description: "",
    body_json: {},
    body_text: "",
    node_type: "search",
    display_props: {},
    query_json: query as Record<string, unknown>,
    view_json: { view: layout, card_density: readConfigRecord(activeView?.config_json).card_density },
    day_date: null,
    sort_order: 0,
    created_at: null,
    updated_at: null,
    archived_at: null,
  };

  return (
    <section className="min-w-0 flex-1 overflow-auto px-6 py-5" data-docs-history-main-scroll="main">
      <div className="mx-auto w-full max-w-5xl">
        <div className="mb-3 flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="grid size-8 place-items-center rounded border text-lg" style={tagColorStyle(tag.color)}>#</span>
              <h1 className="truncate text-3xl font-semibold">{tag.name}</h1>
              <button type="button" className="rounded border px-2 py-0.5 text-xs" style={tagColorStyle(tag.color)}>
                #{tag.name}
              </button>
            </div>
            {tag.description ? <div className="mt-1 text-sm text-muted-foreground">{tag.description}</div> : null}
          </div>
          <div className="flex items-center gap-1">
            <Button type="button" variant="ghost" size="sm" onClick={onDocument}>
              Document
            </Button>
            <Button type="button" size="sm" disabled={creatingTaggedNode} onClick={() => void createTaggedNode()}>
              <Plus className="size-4" />
              {creatingTaggedNode ? "Creating" : "Create new"}
            </Button>
          </div>
        </div>
        <div className="mb-5 flex flex-wrap gap-1 border-b pb-2">
          {viewList.map((view) => (
            <button key={view.id} type="button" className={cn("rounded px-2 py-1 text-xs hover:bg-accent", activeView?.id === view.id && "bg-accent")} onClick={() => changeActiveView(view.id)}>
              {view.name}
            </button>
          ))}
          {!readOnly ? (
            <button type="button" className="rounded px-2 py-1 text-xs text-muted-foreground hover:bg-accent" onClick={beginAddView}>+ Add view</button>
          ) : null}
        </div>
        {showAddView && !readOnly ? (
          <div className="mb-4 grid gap-2 rounded border bg-muted/20 p-3 text-xs md:grid-cols-[minmax(0,1fr)_150px_auto]">
            <Input
              value={newViewName}
              onChange={(event) => setNewViewName(event.target.value)}
              className="h-8 text-xs"
              placeholder="View name"
            />
            <AppSelect
              value={newViewLayout}
              onChange={(event) => setNewViewLayout(event.target.value as SearchView)}
              className="h-8 rounded border bg-background px-2 text-xs"
              title="View layout"
            >
              <option value="list">List</option>
              <option value="table">Table</option>
              <option value="board">Board</option>
              <option value="calendar">Calendar</option>
              <option value="cards">Cards</option>
              <option value="dashboard">Dashboard</option>
              <option value="timeline">Timeline</option>
            </AppSelect>
            <div className="flex gap-1">
              <Button type="button" size="sm" onClick={submitAddView} disabled={readOnly}>保存</Button>
              <Button type="button" variant="ghost" size="sm" onClick={() => setShowAddView(false)}>閉じる</Button>
            </div>
            <textarea
              value={newViewQueryText}
              onChange={(event) => setNewViewQueryText(event.target.value)}
              className="min-h-24 rounded border bg-background p-2 font-mono text-[11px] md:col-span-3"
              spellCheck={false}
              aria-label="View query AST"
            />
          </div>
        ) : null}
        {(layout === "dashboard" || layout === "timeline") ? (
          <GenericSupertagDashboard
            tag={tag}
            nodes={nodes.filter((n) => !n.archived_at && nodeSupertags.some((ns) => ns.node_id === n.id && ns.supertag_id === tag.id))}
            fields={fieldsByTag.get(tag.id) ?? []}
            fieldValues={fieldValues}
            mode={layout}
            onOpenNode={onOpenNode}
          />
        ) : (
        <SearchNodeResults
          apiFetch={apiFetch}
          node={searchNode}
          depth={0}
          nodes={nodes}
          nodeSupertags={nodeSupertags}
          tags={tags}
          fields={fields}
          fieldValues={fieldValues}
          projects={projects}
          fieldsByTag={fieldsByTag}
          allSupertagFields={allSupertagFields}
          context="zoom"
          onCreateRow={() => onCreateTableRow(tag)}
          onFieldValuesChanged={onFieldValuesChanged}
          onSetView={persistActiveViewLayout}
          onSetCardDensity={(density) => {
            if (readOnly || !activeView) return;
            const config_json = { ...readConfigRecord(activeView.config_json), card_density: density };
            if (activeViewIsSaved) void onUpdateView(activeView.id, { config_json });
            else void onCreateView(tag, { name: activeView.name, layout: activeView.layout, config_json }).then((view) => changeActiveView(view.id));
          }}
          onSetSort={!readOnly && activeViewIsSaved ? persistActiveViewSort : undefined}
          onSetQuery={!readOnly && activeViewIsSaved ? persistActiveViewQuery : undefined}
          onOpenNode={onOpenNode}
        />
        )}
      </div>
    </section>
  );
}
