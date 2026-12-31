<script setup lang="ts">
import { Button } from 'frappe-ui'
import { ref } from 'vue'
import TiersPanel from '@/components/billing/TiersPanel.vue'

const isOpen = ref(false)
</script>

<template>
	<div>
		<Button :label="__('See tiers')" @click="isOpen = true" />
		<TiersPanel v-model:open="isOpen" />
	</div>
</template>
