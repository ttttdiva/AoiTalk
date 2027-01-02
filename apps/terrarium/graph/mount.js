import { createApp, h } from 'vue'
import { createPinia } from 'pinia'
import GraphSurface from '@/features/graph/GraphSurface.vue'
import { drawConversationsWith } from '@/features/graph/canvas/opened/nodeConversation'
import { useGraphLiveStore } from '@/features/graph/store/live'
import { useLocaleStore } from '@/platform/i18n/locale'
import { messages } from '@/platform/i18n/locales'
import { graphInput, listen, notice, state } from './bridge.js'
import 'uno.css'
import '@/style.css'
import '@/design/surfaces.css'
import '@/platform/theme/less-motion.css'
import './theme.css'

drawConversationsWith({
  props:['channel','creature','sessionId','sample','box'],
  setup(props) {
    return () => {
      const messages = state.value.messages.filter(m=>props.channel ? m.channel===props.channel.name : m.creature===props.creature.id || m.sender===props.creature.name)
      return h('div',{class:'p-3 overflow-auto kt-text-body'},messages.length ? messages.map(m=>h('p',{class:'mb-3 whitespace-pre-wrap break-words'},[h('strong',m.sender+'  '),m.content_preview])) : '発言はまだありません')
    }
  },
})
let app, live, current
const last = new Map()
function render(data) {
  const sessionId = data.graph.graph_id
  if (sessionId !== current) {
    app?.unmount()
    current = sessionId
    last.clear()
    app = createApp({render:()=>[h(GraphSurface,{sessionId,storeKey:'work:'+sessionId,lockSession:true}),
      notice.value && h('div',{role:'alert',class:'notice'},notice.value)]})
    app.use(createPinia())
    useLocaleStore()._show('ja').then(()=>{ messages.ja['aoitalk.level']='作業の難しさ' })
    live = useGraphLiveStore()
    live.acquire = live.release = live.refresh = () => {}
  }
  live.handleEvent({type:'snapshot',snapshot:{graphs:[graphInput(data.graph)]}})
  // The replay window overlaps on refresh. Pulse once for the newest message per channel.
  const latest = new Map(data.messages.filter(m=>m.channel).map(m=>[m.channel,m]))
  for (const m of latest.values()) {
    if (!m.channel || last.get(m.channel) === m.timestamp) continue
    last.set(m.channel,m.timestamp)
    live.handleEvent({...m,type:'channel_message',graph_id:sessionId})
  }
  if (!app._container) app.mount('#app')
}
listen(render)
