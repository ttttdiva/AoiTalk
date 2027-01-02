import { createSignal, onSettled, Show, untrack } from 'solid-js';
import { api, ApiError, json } from '../../platform';
import { ComboBox } from '../../shell/ComboBox';
import { AppMenu, type MenuItem } from '../apps/AppMenu';
import { saveProject, type BoardSource, type ProjectPatcher } from './boardData';
import { FetchState, FormDialog } from './Controls';
import { useCommand, type Load } from './data';
import { allowed, field, owner, pathId, type Project, type Space, type Workspace } from './model';
import { manages } from './ProjectFields';
import { ColorEditor, type ColorTarget } from './TaskLayout';

export const splitAliases = (text: string) => text.split(/[,、\n]/).map(item => item.trim()).filter(Boolean);
export const spaceOptions = (spaces: readonly Space[], current?: string | null) => [
  { value: '', label: '指定なし' },
  ...spaces.filter(space => space.can_write || space.id === current).map(space => ({ value: space.id, label: space.name })),
];

export type SpaceMenuTarget =
  | { kind: 'all' }
  | { kind: 'none' }
  | { kind: 'shared' }
  | { kind: 'space'; space: Space };

type RenameTarget =
  | { kind: 'project'; project: Project; anchor: HTMLButtonElement; back: HTMLElement }
  | { kind: 'space'; space: Space; anchor: HTMLButtonElement; back: HTMLElement };
type RareTarget = { kind: 'aliases' | 'space'; project: Project; anchor: HTMLButtonElement; back: HTMLElement };
type DeleteTarget = { project: Project; back: HTMLElement };
type ColorState = ColorTarget & { back: HTMLElement };

function restoreFocus(element: HTMLElement) {
  if (element.isConnected) element.focus({ preventScroll: true });
}

function NameDialog(props: {
  ctx: Workspace; target: RenameTarget; onPatched?: ProjectPatcher | undefined; close: () => void; saved: () => void;
}) {
  const target = untrack(() => props.target);
  const save = useCommand(() => props.ctx);
  let input!: HTMLInputElement;
  const isProject = target.kind === 'project';
  const currentName = target.kind === 'project' ? target.project.name : target.space.name;
  onSettled(() => {
    input.focus({ preventScroll: true });
    input.select();
  });
  return <FormDialog anchor={target.anchor} confirmDiscard={false} ctx={props.ctx}
    title={isProject ? 'プロジェクト名を変更' : 'スペース名を変更'} submit="保存"
    busy={save.busy()} error={save.error()} close={props.close} save={(data, done) => {
      const name = field(data, 'name');
      void save.createRequest(async () => {
        if (!name) throw new ApiError(400, isProject ? 'プロジェクト名を入力してください。' : 'スペース名を入力してください。');
        if (target.kind === 'project') {
          const saved = await saveProject(target.project.id, { name });
          props.onPatched?.(target.project.id, 'name', typeof saved.name === 'string' ? saved.name : name, saved.updated_at);
        } else {
          const { id } = target.space;
          const reply = await api<{ success: boolean; space?: Space }>('/api/spaces/' + pathId(id), json('PATCH', { name }));
          if (!reply.success || reply.space?.id !== id) throw new ApiError(502, 'スペースの保存結果を確認できません。');
        }
      }, () => {
        done();
        props.saved();
      });
    }}>
    <label>{isProject ? 'プロジェクト名' : 'スペース名'}
      <input ref={input} name="name" maxlength={isProject ? 255 : 200} required defaultValue={currentName}
        onKeyDown={e => {
          if (e.key === 'Enter' && (e.repeat || e.isComposing || e.keyCode === 229)) e.preventDefault();
        }}/>
    </label>
  </FormDialog>;
}

function RareSetting(props: {
  ctx: Workspace; edit: RareTarget; spaces: Load<{ spaces: Space[] }>; close: () => void; saved: () => void;
}) {
  const edit = untrack(() => props.edit);
  const [spaceId, setSpaceId] = createSignal(() => edit.project.space_id ?? '');
  const save = useCommand(() => props.ctx);
  const aliases = edit.kind === 'aliases';
  return <FormDialog anchor={edit.anchor} ctx={props.ctx} title={aliases ? '別名' : '所属スペース'} submit="保存"
    busy={save.busy()} error={save.error()} close={props.close} save={(data, done) => {
      const body = aliases ? { aliases: splitAliases(field(data, 'aliases')) } : { space_id: spaceId() || null };
      void save.createRequest(() => saveProject(edit.project.id, body), () => {
        done();
        props.saved();
      });
    }}>
    <Show when={aliases} fallback={<>
      <FetchState query={props.spaces}/>
      <Show when={props.spaces.data()}>
        <div class="comboField"><ComboBox label="所属スペース" value={spaceId()} placeholder="現在のスペース" change={id => setSpaceId(id)}
          options={spaceOptions(props.spaces.data()?.spaces ?? [], edit.project.space_id)}/></div>
      </Show></>}>
      <label>別名<input name="aliases" defaultValue={edit.project.aliases?.join('、') ?? ''}/></label>
    </Show>
  </FormDialog>;
}

export function createProjectMenus(options: {
  ctx: () => Workspace;
  board: BoardSource;
  spaces: Load<{ spaces: Space[] }>;
  onPatched?: ProjectPatcher | undefined;
  openProject: (project: Project) => void;
  openMembers: (project: Project) => void;
  createProject: (spaceId: string) => void;
  manageSpaces: (spaceId: string) => void;
  currentProjectId: () => string | undefined;
}) {
  const command = useCommand(options.ctx);
  const [renaming, setRenaming] = createSignal<RenameTarget>();
  const [rare, setRare] = createSignal<RareTarget>();
  const [color, setColor] = createSignal<ColorState>();
  const [deleting, setDeleting] = createSignal<DeleteTarget>();

  function returnTarget(anchor: HTMLButtonElement): HTMLElement {
    return document.activeElement instanceof HTMLElement && document.activeElement !== document.body
      ? document.activeElement
      : anchor;
  }

  function reloadAll() {
    options.ctx().refreshProjects();
    options.spaces.reload();
    options.ctx().refreshScopes?.();
    options.board.reload();
  }

  function toggleProject(project: Project, body: Record<string, unknown>) {
    void command.createRequest(() => saveProject(project.id, body), reloadAll);
  }

  function remove(target: DeleteTarget, data: FormData, done: () => void) {
    const { project } = target;
    void command.createRequest(async () => {
      if (field(data, 'confirm') !== project.name) throw new ApiError(400, 'プロジェクト名が一致しません。');
      const response = await api<{ success: boolean }>('/api/projects/' + pathId(project.id), { method: 'DELETE' });
      if (!response.success) throw new ApiError(409, 'プロジェクトを削除できませんでした。');
    }, () => {
      done();
      setDeleting();
      reloadAll();
      if (options.currentProjectId() === project.id) {
        options.ctx().navigate('projects', undefined, 'space:' + (project.space_id || 'none'));
      }
    });
  }

  function projectItems(project: Project, detail = false): MenuItem[] {
    const ctx = options.ctx();
    const manage = manages(ctx, project);
    const canMembers = allowed(project, ctx.user, 'manage_members');
    const canDelete = owner(project, ctx.user) && project.slug !== 'inbox-project-' + project.owner_id;
    const locked = !ctx.online || command.busy();
    const items: MenuItem[] = [];
    if (!detail) {
      items.push({ label: '開く', run: () => options.openProject(project) });
    }
    if (manage) {
      items.push(
        { label: '名前を変更', disabled: locked, run: anchor => setRenaming({ kind: 'project', project, anchor, back: returnTarget(anchor) }) },
        {
          label: '色を変更', disabled: locked,
          run: anchor => setColor({
            kind: 'projects', id: project.id, name: project.name,
            color: project.color ?? project.metadata?.color, anchor, back: returnTarget(anchor),
          }),
        },
        { label: '所属スペースを変更', disabled: locked, run: anchor => setRare({ kind: 'space', project, anchor, back: returnTarget(anchor) }) },
        { label: '別名を変更', disabled: locked, run: anchor => setRare({ kind: 'aliases', project, anchor, back: returnTarget(anchor) }) },
      );
    }
    if (canMembers) {
      items.push({ label: 'メンバー', run: () => options.openMembers(project) });
    }
    if (manage) {
      items.push(
        {
          label: '参加申請を受け付ける', checked: project.allow_join_requests ?? true, disabled: locked,
          run: () => toggleProject(project, { allow_join_requests: !(project.allow_join_requests ?? true) }),
        },
        {
          label: '完了済みにする', checked: project.is_completed, disabled: locked,
          run: () => toggleProject(project, { is_completed: !project.is_completed }),
        },
      );
    }
    if (canDelete) {
      items.push({ label: 'プロジェクトを削除', danger: true, disabled: locked, run: anchor => setDeleting({ project, back: returnTarget(anchor) }) });
    }
    return items;
  }

  function spaceItems(target: SpaceMenuTarget): MenuItem[] {
    const ctx = options.ctx();
    const locked = !ctx.online || command.busy();
    if (target.kind === 'all') {
      return [
        { label: 'プロジェクトを追加', disabled: locked, run: () => options.createProject('') },
        { label: 'スペースとタグを管理', run: () => options.manageSpaces('') },
      ];
    }
    if (target.kind === 'none') {
      return [
        { label: 'プロジェクトを追加', disabled: locked, run: () => options.createProject('') },
      ];
    }
    if (target.kind === 'shared') {
      return [];
    }
    const { space } = target;
    return [
      ...(space.can_write ? [
        { label: '名前を変更', disabled: locked, run: (anchor: HTMLButtonElement) => setRenaming({ kind: 'space', space, anchor, back: returnTarget(anchor) }) },
        {
          label: '色を変更', disabled: locked,
          run: (anchor: HTMLButtonElement) => setColor({
            kind: 'spaces', id: space.id, name: space.name, color: space.color, anchor, back: returnTarget(anchor),
          }),
        },
        { label: 'このスペースにプロジェクトを追加', disabled: locked, run: () => options.createProject(space.id) },
      ] : []),
      { label: 'タグを管理', run: () => options.manageSpaces(space.id) },
    ];
  }

  function Dialogs() {
    return <>
      <Show when={renaming()} keyed>{target =>
        <NameDialog ctx={options.ctx()} target={target} onPatched={options.onPatched}
          close={() => { setRenaming(); restoreFocus(target.back); }}
          saved={() => { setRenaming(); restoreFocus(target.back); reloadAll(); }}/>}
      </Show>
      <Show when={rare()} keyed>{edit =>
        <RareSetting ctx={options.ctx()} edit={edit} spaces={options.spaces}
          close={() => { setRare(); restoreFocus(edit.back); }}
          saved={() => { setRare(); restoreFocus(edit.back); reloadAll(); }}/>}
      </Show>
      <Show when={color()} keyed>{target =>
        <ColorEditor ctx={options.ctx()} target={target}
          close={() => { setColor(); restoreFocus(target.back); }}
          reload={reloadAll}/>}
      </Show>
      <Show when={deleting()} keyed>{target =>
        <FormDialog danger ctx={options.ctx()} title="プロジェクトを削除" submit="削除する"
          busy={command.busy()} error={command.error()}
          close={() => { setDeleting(); restoreFocus(target.back); }}
          save={(data, done) => remove(target, data, done)}>
          <p>「{target.project.name}」とワークスペース内のファイルを削除します。元に戻せません。</p>
          <label>確認のためプロジェクト名を入力<input required name="confirm" autocomplete="off" /></label>
        </FormDialog>}
      </Show>
    </>;
  }

  return {
    projectItems,
    spaceItems,
    Dialogs,
    error: () => command.error() && !deleting() ? command.error() : '',
  };
}

export type ProjectMenus = ReturnType<typeof createProjectMenus>;

export function ProjectMenu(props: {
  menus: ProjectMenus;
  project: Project;
  detail?: boolean;
  target?: (() => HTMLElement | undefined) | undefined;
  class?: string | (string | undefined)[] | undefined;
}) {
  const items = () => props.menus.projectItems(props.project, !!props.detail);
  const allDisabled = () => !!props.detail && items().every(item => 'run' in item && item.disabled);
  return <Show when={items().length}>
    <AppMenu wide context atPointer target={props.target}
      disabled={allDisabled()}
      class={props.class} ariaLabel="プロジェクトの操作"
      title={props.detail ? 'プロジェクトの操作' : props.project.name + ' の操作'}
      items={items()}>•••</AppMenu>
  </Show>;
}

export function SpaceMenu(props: {
  menus: ProjectMenus;
  space: SpaceMenuTarget;
  label: string;
  target?: (() => HTMLElement | undefined) | undefined;
  class?: string | (string | undefined)[] | undefined;
}) {
  const items = () => props.menus.spaceItems(props.space);
  return <Show when={items().length}>
    <AppMenu wide context atPointer target={props.target}
      class={props.class} ariaLabel="スペースの操作"
      title={props.label + ' の操作'}
      items={items()}>•••</AppMenu>
  </Show>;
}
