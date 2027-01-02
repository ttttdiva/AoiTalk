// KohakuTerrarium v3.0.5 integration by AoiTalk. Run in an exported frontend tree.
import { build } from 'vite'
import { resolve } from 'node:path'
import vue from '@vitejs/plugin-vue'
import UnoCSS from 'unocss/vite'
import AutoImport from 'unplugin-auto-import/vite'
import { texts } from './scripts/vite-texts.mjs'
import { pageScreen } from './scripts/postcss-page-screen.mjs'
import uno from './uno.config.js'

Object.assign(uno.theme.colors, {
  iolite: {DEFAULT:'#036fa6',light:'#b9d7ff',shadow:'#075985'},
  taaffeite: {DEFAULT:'#0284c7',light:'#b9d7ff',shadow:'#075985'},
  warm: {50:'#f7f9fb',100:'#f0f2f5',200:'#dae1e9',300:'#b5bfce',400:'#808c9c',500:'#64748b',
         600:'#454e59',700:'#354155',800:'#333942',900:'#2b3038',950:'#25292f'},
})

// Only the session graph is embedded. Replace KT shell services at their import
// boundary. Keep GraphSurface, its stores, all layouts and useGraphActions.
const ports = [
  'platform/api/api', 'platform/api/apiErrors', 'platform/api/refusals',
  'platform/scope/runtimeScope', 'platform/ws/lastingSocket', 'platform/ws/wsUrl',
  'platform/ws/serverChanges/poller', 'platform/i18n/chineseFont', 'platform/prefs/theme',
  'state/attention/notifications', 'state/sessions/conversations', 'state/sessions/names/useSessionNames',
  'state/machines/cluster', 'state/machines/machineName', 'state/tabs/tabs', 'state/tabs/studioDoor',
  'state/waiting/shownWho', 'features/waiting/model', 'features/waiting/useWaiting',
  'features/budding/asked', 'features/budding/useGiveBack', 'features/cluster/away/useWaitingToast',
  'features/chat/store/inbound/channelDelivery', 'features/chat/store/sending/sentAgain',
  'features/looks/choose/asked', 'features/looks/store/shown', 'features/pointing/pointing',
  'features/models/inventory/useModelNames', 'features/room/attention/attention',
  'ext/kinds/actions/actions', 'ext/kinds/graph/graphSlots',
]
const outside = [
  'GraphInvite', 'NewSession', 'LessonEntry', 'CardFigure', 'SiteChip', 'GraphSlots',
  'ReturnFailed', 'AttentionRule', 'FullBadge', 'SpawnLimits',
]
const scope = {
  name: 'aoitalk-graph',
  enforce: 'pre',
  resolveId(id) {
    // Vite resolves the @ aliases before invoking this hook.
    if (['virtual:kt-texts/loaders', 'virtual:kt-texts/later'].includes(id)) return '\0aoi:' + id
  },
  load(id) {
    if (id === '\0aoi:virtual:kt-texts/loaders') return 'import app from "virtual:kt-texts/app/ja"; export default {ja: async()=>({app})}'
    if (id === '\0aoi:virtual:kt-texts/later') return 'export default {}'
  },
  transform(code,id) {
    if (id.endsWith('/platform/prefs/uiPrefs.js')) return code.replace('typeof localStorage !== "undefined"', 'false')
    if (!id.includes('/features/graph/') || id.includes('?')) return
    // Don't show controls for KT-wide settings, arbitrary providers or other sessions.
    if (id.endsWith('/GraphToolbar.vue')) return code
      .replace(/^    \{ id: "(guest|session)",.*$/gm, '')
      .replace(/^  \{ id: "(guest|session)",.*$/gm, '')
      // Keep search, focus, relayout and fit; only KT sessions have other views/layers.
      .replace('<script setup>', '<script setup>\nimport {overview} from "/bridge.js"')
      .replace('<div class="flex rounded-md', '<template v-if="!overview()"><div class="flex rounded-md')
      .replace('<div class="kt-graph-toolbar-search', '</template><div class="kt-graph-toolbar-search')
    if (id.endsWith('/GraphSurface.vue')) return code.replace('view.setSession(item.key)', 'view.setSession(item.key, {lock:true})').replace(
      'menuItemsFor(target, view, t)', 'allowed(target, menuItemsFor(target, view, t))'
    ).replace('<script setup>', '<script setup>\nimport {allowed,overview} from "/bridge.js"')
      .replace('<footer ', '<footer v-if="!overview()" ')
      .replace('v-if="quickAdd"', 'v-if="quickAdd && !overview()"')
    if (id.endsWith('/NetworkView.vue')) return code
      .replace('<script setup>', '<script setup>\nimport {overview} from "/bridge.js"')
      .replace('@open-chat="onOpen"', '@open-chat="!overview() && onOpen($event)"')
      .replace('@show-card="showCard"', '@show-card="!overview() && showCard($event)"')
      .replace('allowed: () => !props.view.isSample', 'allowed: () => !overview() && !props.view.isSample')
    // KT checks both endpoint ids first. Its authority links participate in the layered
    // network layout and get port arrows; ordinary lineage is an optional dotted overlay.
    if (id.endsWith('/model/data/model.js')) return code
      .replace('id: raw.creature_id || raw.agent_id,', 'id: raw.creature_id || raw.agent_id, work: raw.work,')
      .replace('kind: "lineage",\n      source: child.parentId', 'kind: child.work ? "authority" : "lineage",\n      source: child.parentId')
    if (id.endsWith('/graphTheme.js')) return code.replace('#8A8480', 'var(--kg-mark-iolite)')
    if (id.endsWith('/useStatusText.js')) return code.replace('return (creature) =>', 'return (creature) => creature.work ? creature.work.state :')
    if (id.endsWith('/CreatureNode.vue')) return code
      .replace('<script setup>', '<script setup>\nimport ProviderIcon from "/ProviderIcon.vue"')
      .replace(':data-control=', ':title="c.work?.title" :data-control=')
      .replace('<span class="font-mono text-warm-500 truncate">', '<ProviderIcon v-if="c.work" :provider="c.provider" />$&')
      .replace(`v-if="lod === 'near'"`, `v-if="!c.work && lod === 'near'"`)
    if (id.endsWith('/deleteRequests.js')) return code
      .replace('if (!sel) return null', 'if (!sel || !state.value.editable || sel.kind === "group" || sel.item.id === ownerId()) return null')
      .concat('\nimport {state,ownerId} from "/bridge.js"')
    if (id.endsWith('Details.vue')) return code
      .replace(/^.*@click="stop".*graph.action.stopSession.*$/gm, '')
      .replace('view.setSession(session.id)', 'view.setSession(session.id, {lock:true})')
      .replace(/^.*@click="actions\.open(ChatTab|Inspector).*$/gm, '')
      .replace('v-if="!creature.notBack"', 'v-if="!creature.notBack && creature.id !== ownerId()"')
      .replace('v-if="creature.status ===', 'v-if="creature.id !== ownerId() && creature.status ===')
      .replace('v-if="action"', 'v-if="action && creature.id !== ownerId()"')
      .replace('<script setup>', '<script setup>\nimport {ownerId} from "/bridge.js"')
    if (id.endsWith('/GraphQuickAdd.vue')) return code.replace('graph.quickAdd.config', 'aoitalk.level')
    if (id.endsWith('/FlowHost.vue')) return code.replace('#3A3632','#454e59').replace('#C5BFB7','#dae1e9')
  },
}
await build({
  configFile:false, publicDir:false, define:{'process.env.NODE_ENV':'"production"'},
  resolve:{alias:[
    ...ports.map(p=>({find:'@/'+p,replacement:resolve('bridge.js')})),
    {find:new RegExp('^@/.*/(' + outside.join('|') + ')\\.vue$'),replacement:resolve('absent.js')},
    {find:'@/features/graph/details/CreatureModelPicker.vue', replacement:resolve('Parent.vue')},
    {find:'@',replacement:resolve('src')},
  ]},
  css:{postcss:{plugins:[pageScreen()]}},
  plugins:[scope,vue(),UnoCSS({...uno,configFile:false}),AutoImport({imports:['vue','pinia','vue-router']}),texts()],
  build:{lib:{entry:resolve('mount.js'),name:'KohakuTerrariumGraph',formats:['iife'],fileName:()=> 'graph.js',cssFileName:'graph'},
    license:{fileName:'notices.txt'},reportCompressedSize:false,chunkSizeWarningLimit:4096,
    rolldownOptions:{output:{banner:'/*! KohakuTerrarium 3.0.5 | AoiTalk modified Graph embed. See LICENSE.txt and CHANGE.md */'}}},
})
