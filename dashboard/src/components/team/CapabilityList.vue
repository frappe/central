<script setup lang="ts">
import { computed } from 'vue'
import {
	capabilityLabel,
	groupCapabilitiesByCategory,
} from '@/lib/capabilities'
import { __ } from '@/lib/translate'
import type { CapabilityInfo } from '@/types/api'

interface Props {
	caps: string[]
	palette: CapabilityInfo[]
}

const props = defineProps<Props>()

const groups = computed(() => {
	const granted = new Set(props.caps)

	return groupCapabilitiesByCategory(props.palette).map((group) => {
		const items = group.caps
			.map((cap) => ({
				name: cap.name,
				label: capabilityLabel(cap),
				isGranted: granted.has(cap.name),
			}))
			.sort(
				(first, second) => Number(second.isGranted) - Number(first.isGranted),
			)

		return {
			label: group.label,
			items,
			count: items.filter((item) => item.isGranted).length,
		}
	})
})
</script>

<template>
	<div class="divide-y divide-outline-gray-1">
		<section v-for="group in groups" :key="group.label" class="px-4 py-3">
			<h4 class="flex items-center justify-between gap-2 py-1.5">
				<span class="text-base-medium text-ink-gray-8">{{ group.label }}</span>
				<span class="text-sm tabular-nums text-ink-gray-6">
					{{ __('{0} of {1}', [group.count, group.items.length]) }}
				</span>
			</h4>

			<ul>
				<li
					v-for="item in group.items"
					:key="item.name"
					class="flex items-start gap-2.5 py-1.5 text-p-sm"
					:class="item.isGranted ? 'text-ink-gray-8' : 'text-ink-gray-5'"
				>
					<span
						class="mt-0.5 size-4 shrink-0"
						:class="
							item.isGranted
								? 'lucide-check text-ink-green-7'
								: 'lucide-x text-ink-gray-4'
						"
						role="img"
						:aria-label="item.isGranted ? __('Allowed') : __('Not allowed')"
					/>
					{{ item.label }}
				</li>
			</ul>
		</section>
	</div>
</template>
