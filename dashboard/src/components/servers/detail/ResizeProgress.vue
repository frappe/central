<script setup lang="ts">
import { Tooltip } from 'frappe-ui'
import { computed } from 'vue'
import BorderSpinner from '@/components/common/BorderSpinner.vue'
import { configSpecs } from '@/lib/composed'
import { timeAgo } from '@/lib/datetime'
import { __ } from '@/lib/translate'
import type { ResizeProgress, ResizeProgressStep } from '@/types/servers'

interface ResizeProgressProps {
	progress: ResizeProgress
}

const props = defineProps<ResizeProgressProps>()

function specs(shape: ResizeProgress['target']): string {
	return configSpecs({
		vcpus: shape.vcpus,
		memory_gb: shape.memory_megabytes / 1024,
		disk_gb: shape.disk_gigabytes,
	})
}

const isFailed = computed(() => Boolean(props.progress.error))

type StepTone = ResizeProgressStep['state'] | 'failed'

const tone = (step: ResizeProgressStep): StepTone =>
	isFailed.value && step.state === 'current' ? 'failed' : step.state

const STEP_ICON: Record<ResizeProgressStep['key'], string> = {
	sent: 'lucide-send',
	stopped: 'lucide-power-off',
	applied: 'lucide-scaling',
	started: 'lucide-power',
}
const TILE: Record<StepTone, string> = {
	done: 'border-outline-gray-2 bg-surface-gray-1 text-ink-gray-7',
	current: 'border-outline-gray-2 text-ink-gray-8',
	failed: 'border-outline-red-3 bg-surface-red-2 text-ink-red-7',
	pending: 'border-dashed border-outline-gray-2 text-ink-gray-4',
}
const LABEL: Record<StepTone, string> = {
	done: 'text-ink-gray-6',
	current: 'text-sm-medium text-ink-gray-8',
	failed: 'text-sm-medium text-ink-red-7',
	pending: 'text-ink-gray-4',
}
</script>

<template>
	<section
		role="status"
		aria-live="polite"
		class="flex min-w-0 flex-wrap items-center justify-between gap-x-6 gap-y-3 rounded-6 border px-4 py-3"
		:class="isFailed ? 'border-outline-red-3' : 'border-outline-gray-2'"
	>
		<div class="min-w-0">
			<p class="flex min-w-0 items-center gap-1.5 text-sm-medium">
				<span
					class="shrink-0"
					:class="isFailed ? 'text-ink-red-7' : 'text-ink-gray-6'"
				>
					{{ isFailed ? __('Could not resize to') : __('Resizing to') }}
				</span>
				<span class="min-w-0 truncate text-ink-gray-8"
					>{{ specs(progress.target) }}</span
				>
			</p>
			<p class="mt-1 text-sm text-ink-gray-5 sm:truncate">
				<span v-if="progress.origin" class="hidden sm:inline">
					{{ __('From {0}', [specs(progress.origin)]) }}
					·
				</span>
				{{ __('Started {0}', [timeAgo(progress.started_at)]) }}
			</p>
		</div>

		<ol class="flex min-w-0 max-w-full items-center">
			<template v-for="(step, index) in progress.steps" :key="step.key">
				<li
					v-if="index > 0"
					role="presentation"
					class="resize-connector mx-1 h-px w-3 shrink-0 sm:w-6"
				/>
				<li
					class="flex min-w-0 items-center gap-2"
					:class="{ 'shrink-0': step.state !== 'current' }"
					:aria-current="step.state === 'current' ? 'step' : undefined"
				>
					<Tooltip :text="step.label" :disabled="step.state === 'current'">
						<span
							class="relative grid size-7 shrink-0 place-items-center rounded-4 border"
							:class="TILE[tone(step)]"
							aria-hidden="true"
						>
							<span class="size-3.5" :class="STEP_ICON[step.key]" />
							<span
								v-if="step.state === 'done'"
								class="resize-done-badge absolute -bottom-1 -right-1 grid size-3.5 place-items-center rounded-full bg-surface-gray-9 text-ink-base"
							>
								<span class="lucide-check size-2.5" />
							</span>
							<BorderSpinner
								v-if="tone(step) === 'current'"
								class="text-ink-gray-7"
							/>
						</span>
					</Tooltip>
					<span
						class="min-w-0 text-sm"
						:class="[LABEL[tone(step)], { 'sr-only': step.state !== 'current' }]"
					>
						{{ step.label }}
					</span>
				</li>
			</template>
		</ol>

		<p v-if="progress.error" class="w-full text-p-sm text-ink-red-7">
			{{ progress.error }}
		</p>
	</section>
</template>

<style scoped>
/* Cuts the badge out of the tile, so it reads on any tile color. */
.resize-done-badge {
	box-shadow: 0 0 0 2px var(--surface-base);
}
/* A border-dotted line packs its dots 1px apart; this spaces them like Pilot's stage line. */
.resize-connector {
	background-image: radial-gradient(
		circle,
		var(--outline-gray-4) 0.75px,
		transparent 1px
	);
	background-size: 4px 1px;
	background-position: center;
}
</style>
