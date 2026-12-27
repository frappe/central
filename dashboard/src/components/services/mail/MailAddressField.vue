<script setup lang="ts">
import { Select, TextInput } from 'frappe-ui'
import { computed } from 'vue'
import { __ } from '@/lib/translate'

interface Props {
	/** The domains the address can be on. The first one is selected at the start. */
	domains: string[]
	label: string
	placeholder?: string
	disabled?: boolean
}

const props = defineProps<Props>()

/** The whole address, such as jane@example.com. It is empty until a name is typed. */
const address = defineModel<string>({ required: true })

const parts = computed(() => {
	const [localPart = '', domain = ''] = address.value.split('@')
	return { localPart, domain: domain || props.domains[0] || '' }
})

const localPart = computed({
	get: () => parts.value.localPart,
	set: (value: string) => (address.value = `${value}@${parts.value.domain}`),
})
const domain = computed({
	get: () => parts.value.domain,
	set: (value: string) => (address.value = `${parts.value.localPart}@${value}`),
})

const domainOptions = computed(() =>
	props.domains.map((name) => ({ label: `@${name}`, value: name })),
)
</script>

<template>
	<div class="flex items-end gap-2">
		<TextInput
			v-model="localPart"
			class="min-w-0 flex-1"
			autofocus
			:label="label"
			:placeholder="placeholder"
			required
			pattern="[A-Za-z0-9._\-]+"
			:title="__('Letters, digits, dots, hyphens and underscores.')"
			autocomplete="off"
			autocapitalize="off"
			spellcheck="false"
			:disabled="disabled"
		/>
		<Select
			v-model="domain"
			class="w-fit max-w-[50%]"
			:options="domainOptions"
			:aria-label="__('Domain')"
			side="bottom"
			:disabled="disabled"
		/>
	</div>
</template>
