<script setup lang="ts">
import { Badge } from 'frappe-ui'

interface Resource {
	type: string
	value: string
}

interface Props {
	plan?: string
	server: string
	price: string
	cycle?: string
	resources: Resource[]
	tags: string[]
}

defineProps<Props>()
const emit = defineEmits<{ rename: [] }>()

const tiles = [
	{ type: 'Compute', label: 'vCPU', icon: 'lucide-cpu' },
	{ type: 'Memory', label: 'Memory', icon: 'lucide-memory-stick' },
	{ type: 'Disk', label: 'SSD', icon: 'lucide-database' },
]
</script>

<template>
	<section class="space-y-5 border-t border-outline-gray-1 p-6">
		<p class="text-sm text-ink-gray-5">Summary</p>
		<div class="flex items-center justify-between gap-4">
			<div class="min-w-0 space-y-1.5">
				<h2 class="truncate text-2xl-semibold text-ink-gray-9">
					{{ plan || 'No plan selected' }}
				</h2>
				<p class="flex min-w-0 items-center gap-2 text-base text-ink-gray-5">
					<span class="truncate">{{ server }}</span>
					<button
						type="button"
						class="shrink-0 rounded-2 text-ink-gray-7 underline underline-offset-2 hover:text-ink-gray-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
						@click="emit('rename')"
					>
						Rename
					</button>
				</p>
			</div>
			<p class="shrink-0 text-4xl-semibold text-ink-gray-9">
				{{ price }}
				<span v-if="cycle" class="text-lg text-ink-gray-5">/{{ cycle }}</span>
			</p>
		</div>

		<dl
			class="grid grid-cols-2 divide-outline-gray-2 rounded-6 border border-outline-gray-2 md:grid-cols-3 md:divide-x"
		>
			<div
				v-for="tile in tiles"
				:key="tile.type"
				class="flex items-center gap-3 px-4 py-4"
			>
				<span
					class="grid size-10 shrink-0 place-items-center rounded-6 bg-surface-gray-1"
					aria-hidden="true"
				>
					<span :class="[tile.icon, 'size-5 text-ink-gray-6']" />
				</span>
				<div class="min-w-0">
					<dd class="truncate text-xl-semibold text-ink-gray-9">
						{{ resources.find((r) => r.type === tile.type)?.value ?? '—' }}
					</dd>
					<dt class="text-base text-ink-gray-5">{{ tile.label }}</dt>
				</div>
			</div>
		</dl>

		<div class="flex flex-wrap gap-2">
			<Badge
				v-for="tag in tags"
				:key="tag"
				:label="tag"
				variant="outline"
				size="lg"
			/>
		</div>

		<slot />
	</section>
</template>
