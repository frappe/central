<script setup lang="ts">
import { Button } from 'frappe-ui'

interface Props {
	message: string
}

defineProps<Props>()

defineEmits<{ retry: [] }>()
</script>

<template>
	<div role="alert" class="flex flex-wrap items-center justify-between gap-3">
		<p class="text-p-sm text-ink-gray-6">{{ message }}</p>

		<Button :label="__('Retry')" @click="$emit('retry')" />
	</div>
</template>
