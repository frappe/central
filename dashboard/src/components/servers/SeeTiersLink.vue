<script setup lang="ts">
import { ref } from 'vue'
import TiersPanel from '@/components/billing/TiersPanel.vue'

const isOpen = ref(false)
</script>

<template>
	<div>
		<button
			type="button"
			class="rounded-2 text-ink-gray-8 underline underline-offset-2 hover:text-ink-gray-9 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-outline-gray-4"
			@click="isOpen = true"
		>
			{{ __('See tiers') }}
		</button>
		<TiersPanel v-model:open="isOpen" />
	</div>
</template>
