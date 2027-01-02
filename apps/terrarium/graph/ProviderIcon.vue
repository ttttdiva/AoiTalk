<template>
  <img v-if="images[brand]" :src="images[brand]" :data-provider-brand="brand" class="shrink-0" width="14" height="14" alt="" />
  <svg v-else-if="logoPaths[brand]" :data-provider-brand="brand" class="shrink-0" width="14" height="14" :viewBox="logoBoxes[brand] || '0 0 24 24'" fill="currentColor" fill-rule="evenodd" aria-hidden="true">
    <path v-for="path in logoPaths[brand]" :key="path" :d="path" />
  </svg>
</template>
<script setup>
import { computed } from 'vue'
import { providerBrand } from './providerBrands'
import { logoPaths, logoBoxes } from './providerLogoPaths'
import aoitalk from './aoitalk.svg'
import sglang from './sglang.png'
const images = {aoitalk, sglang}
const props = defineProps(['provider'])
const brand = computed(() => providerBrand(props.provider))
</script>
