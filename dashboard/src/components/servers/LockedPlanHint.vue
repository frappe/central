<script setup lang="ts">
import { HoverCard } from 'frappe-ui'
import { computed } from 'vue'
import ContactSupportLink from '@/components/common/ContactSupportLink.vue'
import { useSpendingLimits } from '@/composables/useSpendingLimits'
import type { LimitAdvice } from '@/types/api'

interface Props {
	label: string
	advice: LimitAdvice | null
}

const props = defineProps<Props>()

const TIERS_DOCS_URL =
	'https://docs.frappe.io/cloud/new/billing/limits#move-to-a-higher-tier'

const { levels, requirementsFor } = useSpendingLimits()
const requirements = computed(() => {
	const level = levels.value.find(({ tier }) => tier === props.advice?.tier)
	return level ? requirementsFor(level) : []
})
</script>

<template>
	<slot v-if="!advice" />
	<HoverCard
		v-else
		side="bottom"
		align="center"
		:offset="8"
		arrow
		:hover-delay="150"
		:leave-delay="150"
	>
		<template #trigger="{ setOpen }">
			<!-- Touch screens have no hover. -->
			<div
				tabindex="0"
				@click="setOpen(true)"
				role="group"
				:aria-label="`${label}. ${advice.reason}. ${advice.detail}`"
				class="grid cursor-not-allowed rounded-6 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-outline-gray-4"
			>
				<!-- A disabled button swallows the hover. -->
				<div class="pointer-events-none grid"><slot /></div>
			</div>
		</template>
		<template #default>
			<div class="w-64 space-y-3 p-3 text-p-sm text-ink-gray-6">
				<p>{{ advice.detail }}</p>
				<ul v-if="requirements.length" class="space-y-1.5">
					<li
						v-for="{ text, met, have } in requirements"
						:key="text"
						class="flex items-center gap-2"
					>
						<span
							class="size-3.5 shrink-0"
							:class="met ? 'lucide-circle-check text-ink-green-6' : 'lucide-circle-dashed text-ink-gray-5'"
							aria-hidden="true"
						/>
						<span class="text-ink-gray-8">{{ text }}</span>
						<span v-if="have" class="ml-auto tabular-nums">
							{{ met ? __('Done') : __('{0} so far', [have]) }}
						</span>
					</li>
				</ul>
				<div
					v-if="advice.tier || advice.needsSupport"
					class="flex items-center gap-4"
				>
					<a
						v-if="advice.tier"
						:href="TIERS_DOCS_URL"
						target="_blank"
						rel="noopener"
						class="text-ink-gray-8 underline underline-offset-2 hover:text-ink-gray-9"
						>{{ __('How tiers work') }}</a
					>
					<ContactSupportLink
						v-else
						:context="{ Topic: 'Higher spending limit' }"
					>
						{{ __('Contact support') }}
					</ContactSupportLink>
				</div>
			</div>
		</template>
	</HoverCard>
</template>
