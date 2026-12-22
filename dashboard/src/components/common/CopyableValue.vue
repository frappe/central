<script setup lang="ts">
import { Button, Tooltip } from 'frappe-ui'
import { computed } from 'vue'
import { copyToClipboard } from '@/lib/clipboard'
import { reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

interface CopyableValueProps {
	value: string
	/** Names the value in the accessible label and the toast, such as "IPv6 address". */
	label: string
	/** A block shows the value in a full-width box with a copy button, for a command. */
	block?: boolean
}

defineOptions({ inheritAttrs: false })

const props = defineProps<CopyableValueProps>()

// The label inside a sentence: "Base URL" reads "base URL", and "API key" keeps its acronym.
const labelInSentence = computed(() =>
	/^\p{Lu}{2}/u.test(props.label)
		? props.label
		: props.label.charAt(0).toLowerCase() + props.label.slice(1),
)

async function copy(): Promise<void> {
	if (await copyToClipboard(props.value)) {
		successToast(__('{0} copied', [props.label]))
		return
	}
	reportError(
		__('Could not copy the {0}. Select it and copy it manually.', [
			labelInSentence.value,
		]),
	)
}
</script>

<template>
	<div
		v-if="block"
		v-bind="$attrs"
		class="flex w-full items-start gap-2 rounded-4 bg-surface-gray-2 py-1 pl-3 pr-1 font-mono text-p-sm text-ink-gray-9"
	>
		<span class="min-w-0 flex-1 break-all py-1">{{ value }}</span>
		<Tooltip :text="__('Copy the {0}', [labelInSentence])" :hover-delay="0">
			<Button
				variant="ghost"
				icon="lucide-copy"
				:label="__('Copy {0}', [labelInSentence])"
				@click="copy"
			/>
		</Tooltip>
	</div>
	<Tooltip
		v-else
		:text="__('Click to copy the {0}', [labelInSentence])"
		:hover-delay="0"
	>
		<button
			v-bind="$attrs"
			type="button"
			class="-mx-1 min-w-0 cursor-copy break-all rounded-4 px-1 text-left font-mono text-sm text-ink-gray-7 hover:bg-surface-gray-2 hover:text-ink-gray-9 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
			:aria-label="__('Copy {0} {1}', [labelInSentence, value])"
			@click="copy"
		>
			{{ value }}
		</button>
	</Tooltip>
</template>
