import { reactive, shallowRef } from 'vue'

export const state = shallowRef(null)
export const theme = reactive({dark:false})
export const overview = () => state.value?.graph.kind === 'work' && !state.value.member_id
export const ownerId = () => state.value.graph.root_id
// Keep KT ids, parent ids and wires intact. Only shorten the resolved display labels.
export function graphInput(graph) {
  if (!overview()) return graph
  return {...graph, creatures:graph.creatures.map(c => {
    const model = c.model.replace(/(?:\([^()]*\))+$/, '') || c.model
    const label = c.name.startsWith(c.model) ? c.name.slice(c.model.length).trim() : c.name
    const name = [c.role, c.relation || c.notice || (label !== c.role && label)].filter(Boolean).join(' · ')
    const title = [...new Set([c.role, c.name, c.model, c.state, c.relation, c.notice, c.purpose].filter(Boolean))].join('\n')
    return {...c, name, model, work:{state:c.state, title}}
  })}
}

const pending = new Map()
let seq = 0, port
export function listen(render) {
  window.addEventListener('message', event => {
    if (port || event.source !== parent || event.data?.type !== 'init' || !event.ports[0]) return
    port = event.ports[0]
    port.onmessage = ({data:m}) => {
      if (m.type === 'result') {
        const call = pending.get(m.id)
        if (!call) return
        pending.delete(m.id)
        if (m.error) call.reject(new Error(m.error))
        else call.resolve(m.result)
      } else if (m.type === 'snapshot') {
        state.value = m.data
        theme.dark = m.dark
        document.documentElement.classList.toggle('dark', m.dark)
        document.documentElement.classList.toggle('readonly', !m.data.editable)
        render(m.data)
      }
    }
  })
  parent.postMessage({type:'ready'}, '*')
  window.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('[role=dialog], [role=menu], .kt-graph-opened')) port?.postMessage({type:'close'})
  })
}

export function change(session, action, args) {
  return new Promise((resolve,reject) => {
    if (!state.value.editable || session !== state.value.graph.graph_id) throw new Error('作業中の担当だけ編集できます')
    const id = ++seq
    pending.set(id,{resolve,reject})
    port.postMessage({type:'action',id,session,action,args})
  })
}
export const configAPI = {
  listCreatures: () => state.value.levels.map(path => ({path, name:path, description:({light:'軽い作業', standard:'標準', hard:'難しい作業'})[path]})),
}
export const sessionAPI = {
  addCreature: (s,{name,configPath,listenChannels,sendChannels}) => change(s,'add',{name,level:configPath,listenChannels,sendChannels}),
  removeCreature: (s,creature,{subtree=false}) => change(s,'remove',{creature,subtree}),
}
export const terrariumAPI = {
  addChannel: (s,name,kind,description) => change(s,'channel',{name,description}),
  removeChannel: (s,channel) => change(s,'deleteChannel',{channel}),
  updateChannel: (s,channel,{closed}) => change(s,'updateChannel',{channel,closed}),
  sendToChannel: (s,channel,content,sender,reply,message_id) => change(s,'send',{channel,content,message_id}),
  wireCreature: (s,creature,channel,direction) => change(s,'wire',{creature,channel,direction}),
  unwireCreature: (s,creature,channel,direction) => change(s,'unwire',{creature,channel,direction}),
  connect: (s,sender,receiver) => change(s,'connect',{sender,receiver}),
  startCreature: (s,creature) => change(s,'start',{creature}),
  stopCreature: (s,creature) => change(s,'stop',{creature}),
  interruptCreature: (s,creature) => change(s,'interrupt',{creature}),
}
export const wiringAPI = {
  addOutput: (s,creature,{to,with_content,prompt}) => change(s,'output',{creature,to,with_content,prompt}),
  removeOutput: (s,creature,edge) => change(s,'deleteOutput',{creature,edge}),
}
export const runtimeGraphAPI = {snapshot:()=>({graphs:[state.value.graph]})}
const excluded = ['open-tab','inspect','make-creature','save-team','stop-session','invite','rename','look','bud','give-back']
export function allowed(target,items) {
  if (overview()) return items.filter(i => ['fit','focus','relayout'].includes(i.id))
  const root = target.kind === 'creature' && target.item.id === ownerId()
  return items.filter(i => !excluded.includes(i.id) && !(root && ['start','stop','interrupt','remove'].includes(i.id))
    && (state.value.editable || ['chat','details','fit','focus','relayout','toggle-collapse'].includes(i.id)))
}

export const notice = shallowRef('')
let timer
export function tell(text) {
  notice.value = text
  clearTimeout(timer)
  timer = setTimeout(()=>notice.value='',5000)
}
export const useNotificationsStore = () => ({push:({title,body})=>tell(body || title)})
export const apiErrorDetail = error => error.message
export const useThemeStore = () => theme
export const useSessionNames = () => ({nameOf:()=>state.value.graph.name})
export const useModelNames = () => name => name
export const getRuntimeScope = () => 'work'
export const useWaiting = () => ({items:shallowRef([])})
export const lastingSocket = () => ({status:shallowRef('open')})
export const looksShown = shallowRef(false)
export const channelMessageId = () => crypto.randomUUID()
export const idFor = (place,text,make) => make()
export const sendUnder = (id,place,post) => post()
export const machineName = () => 'AoiTalk'
export const useWaitingToast = () => noop
export const actionMenuItems = () => []
export const agentAPI = {}
export const TOGETHER_MS = 0
// No shell tabs, extensions, settings or global feed in a single-session embed.
function noop() {}
export {
  noop as askForBud,noop as askForLook,noop as bringFont,noop as canBecomeTwo,
  noop as createChangePoller,noop as creaturesOf,noop as did,noop as graphNodeInfo,
  noop as hasLook,noop as isActionMenuId,noop as makeCreature,noop as noteDelivery,
  noop as openSocket,noop as placeOf,noop as ruleOf,noop as runActionMenuId,noop as saveTeam,
  noop as unansweredFrom,noop as useAttentionOfAll,noop as useClusterStore,noop as useConversationsStore,
  noop as useGiveBack,noop as useTabsStore,noop as waiterKey,
}
