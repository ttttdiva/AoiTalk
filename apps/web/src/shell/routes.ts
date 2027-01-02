import { basePath, type Route } from '../platform';
import { persona } from './persona';

export const navigation = [
  { key: 'today', icon: 'calendar', title: '今日' },
  { key: 'meeting', icon: 'docs', title: '議事録' },
  { key: 'clip', icon: 'edit', title: 'クリップ' },
  { key: 'photos', icon: 'files', title: '写真' },
  { key: 'chat', icon: 'conversations', title: 'チャット' },
  { key: 'tasks', icon: 'tasks', title: 'タスク' },
  { key: 'calendar', icon: 'calendar', title: 'カレンダー' },
  { key: 'docs', icon: 'docs', title: 'Docs' },
  { key: 'files', icon: 'files', title: 'ファイル' },
  { key: 'projects', icon: 'projects', title: 'プロジェクト' },
  { key: 'reports', icon: 'reports', title: 'レポート' },
  // edition:personal begin autonomy-ui
  { key: 'desk', icon: 'jobs', title: 'AoiDots' },
  { key: 'work', icon: 'conversations', title: 'チャット' },
  { key: 'board', icon: 'tasks', title: 'カンバン' },
  { key: 'made', icon: 'files', title: '作った物' },
  { key: 'confirm', icon: 'check', title: '確認' },
  { key: 'opportunities', icon: 'projects', title: '案件探し' },
  { key: 'sns', icon: 'jobs', title: 'SNS' },
  { key: 'work-settings', icon: 'settings', title: '担当の設定' },
  { key: 'automation-settings', icon: 'automation', title: '自動化' },
  // edition:personal end autonomy-ui
  { key: 'apps', icon: 'apps', title: 'Apps' },
  { key: 'memories', icon: 'memories', title: '個人の記憶' },
  // edition:personal begin personal
  { key: 'characters', icon: 'people', title: 'キャラクター' },
  { key: 'model-lab', icon: 'server', title: 'モデルラボ' },
  { key: 'personal', icon: 'personal', title: 'ユーザー情報' },
  { key: 'personal', icon: 'personal', title: '家計', id:'finance' },
  { key: 'personal', icon: 'personal', title: '健康', id:'health' },
  // edition:personal end personal
  { key: 'notifications', icon: 'notifications', title: '通知' },
  { key: 'settings', icon: 'settings', title: '設定' },
] as const;
export type NavItem = (typeof navigation)[number] & { readonly id?: string };

// Keep shortcuts fixed across profiles.
export const primaryPages = ['today','chat','tasks','docs','files','apps'] as const;
export const utilityPages = ['settings'] as const;
const railTitles: Record<string, string> = {
  today: 'Today', chat: 'Chat', tasks: 'Task', files: 'Files', settings: 'Settings',
};
export const railTitle = (link: NavItem) => railTitles[link.key] ?? link.title;

const shortcuts: Record<string, string> = {
  chat: '1', tasks: '2', calendar: '3', docs: '4', files: '5', projects: '6', apps: '7', reports: '8', desk: '9', settings: '0',
};
export const shortcutFor = (link: NavItem) => shortcuts[link.key];

export const routeTitle = (section: string) =>
  // edition:personal begin character
  section === 'characters' ? persona.noun :
  // edition:personal end character
  // edition:personal begin personal
  section === 'personal-agent' ? '個人Agent' :
  // edition:personal end personal
  navigation.find(n => n.key === section)?.title ?? 'AoiTalk';

export const featureFor = (section:string) => {
  if (['work-settings','automation-settings'].includes(section)) return 'settings';
  if (['projects','calendar','reports'].includes(section)) return 'tasks';
  if (['desk','confirm','opportunities','sns'].includes(section)) return 'operations';
  if (section==='board') return 'work';
  if (section==='made') return 'files';
  if (['meeting','clip'].includes(section)) return 'docs';
  if (section==='photos') return 'files';
  return section;
};

export function screenRoute(route:Route):Route {
  const {section,id,sub} = route;
  if (section==='work-settings' || section==='automation-settings') return {section:'settings',id:'assignees',sub:section==='work-settings' ? id || 'selection' : 'automation'+(id?'~'+id:'')};
  if (featureFor(section)==='operations') {
    if (section==='desk') return {section:'operations'};
    return {section:'operations',id:section,...(id && {sub:id})};
  }
  if (section==='photos') return {section:'files',sub:'photos'};
  if (section==='meeting' || section==='clip') return {section:'docs',...(sub && {id:sub})};
  return route;
}

export function hashFor(section: string, id?: string, sub?: string) {
  if (section === 'files' || section === 'filer') return '#/files';
  return '#/' + [section, ...(id || sub ? [id || ''] : []), ...(sub ? [sub] : [])]
    .map(x => encodeURIComponent(x)).join('/');
}

// Keep private identifiers (including filesystem paths) out of HTTP request logs.
export function routeUrl(section: string, id?: string, sub?: string) {
  if (import.meta.env.DEV && new URLSearchParams(location.search).get('fake')==='1') {
    return basePath() + (section==='files' ? '/filer?fake=1' : '/?fake=1'+hashFor(section,id,sub));
  }
  if (section === 'files' || section === 'filer') return basePath() + '/filer';
  if (['today','work','board','desk','confirm','sns','opportunities','work-settings','automation-settings','made','photos','meeting','clip','model-lab'].includes(section)) return basePath() + '/' + hashFor(section, id, sub);
  return basePath() + '/' + section + (id || sub ? hashFor(section, id, sub) : '');
}

// Only an app-created entry for the signed-in user may restore a Files location.
export function routeState(route: Route, owner: string) {
  return route.section === 'files' ? { files: { owner, id: route.id, sub: route.sub } } : null;
}

export function currentRoute(owner?: string): Route {
  const pathname = location.pathname.slice(basePath().length);
  const route = readRoute(location.hash.startsWith('#/') ? location.hash : '#' + (pathname || '/') + location.search);
  if (/^#\/(operations|automation|agents|agent-map|settings\/(?:agent-map|agent-composition))(?:[/?]|$)/.test(location.hash || '#'+pathname)) {
    history.replaceState(history.state,'',routeUrl(route.section,route.id,route.sub));
    return route;
  }
  if (route.section !== 'files') return route;
  const canonical = routeUrl('files');
  if (location.href !== location.origin + canonical) {
    history.replaceState(history.state, '', canonical);
  }
  const saved = history.state?.files;
  if (owner && saved?.owner === owner &&
      (saved.id === undefined || typeof saved.id === 'string') &&
      (saved.sub === undefined || typeof saved.sub === 'string')) {
    return { section: 'files', ...(saved.id && {id:saved.id}), ...(saved.sub && {sub:saved.sub}) };
  }
  return { section: 'files' };
}

const settingsItems = ['selection','providers','models','skills','automation','resources','connections','advanced'];
const isolated = (value?: string) => !!value && (value === '.' || value === '..');

/** 業務の画面の場所。画面を5つのタブにまとめる前のリンクも、同じ対象を開く。
 * confirm/<対象>、opportunities/<案件>、sns/<チャンネル|item~企画|research~調査>、settings/<項目>~<対象>、それ以外はカード。 */
function dotsRoute(section: string, id: string | undefined, sub: string | undefined, extra: string | undefined,
  one: (name: string) => string | undefined, readOnly: boolean): Route | undefined {
  const at = (tab: string, target?: string): Route => ({ section: tab==='settings'?'work-settings':tab, ...(target && { id: target }) });
  const setting = (item: string, target?: string) => at('settings', item + (target ? '~' + target : ''));
  if (isolated(id) || isolated(sub) || isolated(extra)) return undefined;
  if (section === 'automation') return setting('automation', id && id + (sub === 'edit' ? '~edit' : ''));
  // edition:personal begin autonomy-ui
  if (section === 'agents' || section === 'agent-map') return setting('selection');
  // edition:personal end autonomy-ui
  if (!id) {
    switch (one('tab')) {
      case 'studio': case 'personas': case 'generation': case 'pipeline': {
        const content = one('content'), stage = one('stage');
        if (!content) return at('sns', one('persona'));
        return at('sns', 'item~' + content + (stage === 'generation' ? one('creation') === 'existing' ? '~assets' : '~generation'
          : stage === 'qa' || stage === 'publish' ? '~variants' : ''));
      }
      case 'research': return at('sns', one('routine_id') && 'research~' + one('routine_id'));
      case 'calendar': return at('sns');
      case 'connections': return setting('connections', one('connection_id'));
      case 'opportunities': return at('opportunities', one('opportunity_id'));
      case 'actions': {
        const action = one('action_id') || one('action');
        return at('confirm', action && (readOnly ? 'read~' : 'act~') + action);
      }
      case 'resources': return setting('resources', one('resource_id'));
      case 'automations': return setting('automation');
      case 'agents': return setting('selection');
      default: return at('desk');
    }
  }
  switch (id) {
    case 'confirm': case 'opportunities': case 'sns': return at(id, sub);
    case 'actions': return at('confirm', sub && 'act~' + sub);
    case 'review': return at('confirm', sub && 'read~' + sub);
    case 'studio': return at('sns', sub);
    case 'content': return at('sns', sub && 'item~' + sub);
    case 'research': return at('sns', sub && 'research~' + sub);
    case 'calendar': return at('sns');
    case 'resources': case 'connections': return setting(id, sub);
    case 'control': return setting('selection');
    case 'overview': return at('desk');
    case 'settings': return sub && !settingsItems.includes(sub.split('~')[0]!) ? at('settings') : at('settings', sub);
    default: return at('work',id);
  }
}

/** Only known application routes are accepted, and URL segments are decoded exactly once. */
export function readRoute(fragment: string): Route {
  if (/^#\/(?:\?|$)/.test(fragment)) return {section:'today'};
  const fallback = { section: 'chat' };
  if (!fragment.startsWith('#/')) return fallback;
  try {
    const first = decodeURIComponent(fragment.slice(2).split(/[/?]/, 1)[0] ?? '');
    if (first === 'files' || first === 'filer') return { section: 'files' };
    const segments = fragment.slice(2).split('?')[0]?.split('/').map(decodeURIComponent) ?? [];
    const query = new URLSearchParams(fragment.includes('?') ? fragment.slice(fragment.indexOf('?') + 1) : '');
    const one = (name:string) => {
      const values = query.getAll(name);
      return values.length === 1 && values[0] ? values[0] : undefined;
    };
    let [section, id, sub, extra] = segments;
    if (!section || segments.length > 4 || segments.some(v => Array.from(v).some(c => c.charCodeAt(0) < 32))) return fallback;
    if (section === 'automation'
      // edition:personal begin autonomy-ui
      || section === 'operations' || section === 'agents' || section === 'agent-map'
      // edition:personal end autonomy-ui
    ) {
      return dotsRoute(section, id, sub, extra, one, query.getAll('read_only').includes('1')) ?? fallback;
    }
    if (section === 'chat') id ||= one('s');
    if (section === 'docs') id ||= one('node_id');
    if (section === 'projects') id ||= one('project_id');
    if (section === 'apps' && id !== 'repositories') sub ||= one('project_id');
    if (section === 'tasks') {
      id ||= one('detail');
      sub ||= one('browse_project_id') || one('project_id');
    }
    if (section === 'memory') section = 'memories';
    // edition:personal begin personal
    if (section === 'personal-finance' || section === 'personal-career' || section === 'personal-ledger') {
      sub = id;
      id = section.slice(9);
      section = 'personal';
    }
    // edition:personal end personal
    if (section === 'settings') {
      if (id === 'agent-map' || id === 'agent-composition') return { section: 'work-settings', id: 'selection' };
      if (id === 'llm-model') id = 'models';
      // edition:personal begin personal
      if (id === 'model-lab' && sub) { section = 'model-lab'; id = 'run'; }
      // edition:personal end personal
      if (id === 'rig-editor') { section = 'characters'; id = sub; sub = extra ? 'rig:' + extra : undefined; }
    }
    if (section === 'change-password') { section = 'settings'; id = 'password'; }
    if ([id, sub].some(value => value && (value === '..' || value === '.' ||
      Array.from(value).some(c => c.charCodeAt(0) < 32)))) return fallback;
    if (!navigation.some(n => n.key === section)
      // edition:personal begin personal
      && section !== 'personal-agent'
      // edition:personal end personal
    ) return fallback;
    return { section, ...(id && {id}), ...(sub && {sub}) };
  } catch {
    return fallback;
  }
}

/** A login return path is data, never a URL to open. Whitelist it through the workspace router. */
export function loginDestination(raw:string|null):Route {
  if (!raw || raw === '/at') return {section:'today'};
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return {section:'chat'};
  const target = raw.replace(/^\/at(?=\/)/, '');
  if (target.startsWith('/#/')) return readRoute(target.slice(1));
  const hash = target.indexOf('#');
  if (hash !== -1) {
    const page = target.slice(0,hash);
    const route = readRoute(target.slice(hash));
    return page === '/' + target.slice(hash + 2).split(/[/?]/, 1)[0] || page === '/' + route.section || (page === '/filer' && route.section === 'files')
      ? route : {section:'chat'};
  }
  return readRoute('#' + target);
}

export function requestReset(fragment: string): string | null {
  if (fragment.split('?')[0] !== '#/reset-password') return null;
  const parts = new URLSearchParams(fragment.split('?')[1]).getAll('token');
  return (parts.length === 1 && (parts[0]?.length ?? 0) <= 8192) ? (parts[0] ?? '') : '';
}
