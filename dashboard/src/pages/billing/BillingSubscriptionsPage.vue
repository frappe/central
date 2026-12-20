<script setup lang="ts">
import { ScrollArea } from 'frappe-ui'
import SubscriptionsCard from '@/components/billing/SubscriptionsCard.vue'
</script>

<template>
	<ScrollArea class="h-full">
		<div class="p-3 md:p-4">
			<SubscriptionsCard full />
		</div>
	</ScrollArea>
</template>
