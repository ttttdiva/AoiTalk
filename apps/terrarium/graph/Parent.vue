<template>
  <span class="font-mono">{{ creature.model }}</span>
  <label v-if="state.editable && state.graph.can_parent && creature.id !== ownerId()" class="flex items-center gap-2 mt-2">
    親
    <select class="kt-graph-select min-w-0" :value="creature.parentId || ''" @change="move">
      <option disabled value="">未指定</option>
      <option v-for="c in choices" :key="c.id" :value="c.id">{{ c.name }}</option>
    </select>
  </label>
</template>
<script setup>
import { state, ownerId, change, tell } from './bridge.js'
const props = defineProps(['creature','view'])
const choices = computed(() => {
  const nodes = props.view.model.creatures
  const below = new Set([props.creature.id])
  for (let size = -1; size !== below.size;) {
    size = below.size
    for (const c of nodes) if (below.has(c.parentId)) below.add(c.id)
  }
  return nodes.filter(c => !below.has(c.id))
})
async function move(e) {
  const child = props.creature
  const parent = e.target.value
  e.target.value = child.parentId || ''
  try { await change(child.sessionId,'parent',{child:child.id,parent}) }
  catch (error) { tell(error.message) }
}
</script>
