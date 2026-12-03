<script setup lang="ts">
interface Fact {
	icon: string
	label: string
}

interface Props {
	icon: string
	title: string
	facts: Fact[]
}

defineProps<Props>()
</script>

<template>
	<header
		class="flex flex-col gap-4 rounded-6 border border-outline-gray-2 p-4 md:flex-row md:items-center md:justify-between"
	>
		<div class="flex min-w-0 items-center gap-3">
			<span
				class="grid size-10 shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-ink-gray-6"
			>
				<span :class="icon" class="size-5" aria-hidden="true" />
			</span>

			<div class="min-w-0 space-y-1.5">
				<h1 class="truncate text-xl-semibold text-ink-gray-9">{{ title }}</h1>

				<ul class="flex flex-wrap items-center gap-x-4 gap-y-1">
					<li
						v-for="fact in facts"
						:key="fact.icon"
						class="flex items-center gap-1.5 text-sm text-ink-gray-5"
					>
						<span
							:class="fact.icon"
							class="size-3.5 shrink-0"
							aria-hidden="true"
						/>
						{{ fact.label }}
					</li>
				</ul>
			</div>
		</div>

		<div v-if="$slots.default" class="flex shrink-0 items-center gap-2">
			<slot />
		</div>
	</header>
</template>
