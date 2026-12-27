<script setup lang="ts">
import { Alert, Button, Dialog, FormControl } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import DialogScrollList from '@/components/common/DialogScrollList.vue'
import FirewallRulesEditor from '@/components/servers/firewall/FirewallRulesEditor.vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { type FirewallRules, getRulesError, PRESETS } from '@/lib/firewall'
import { __ } from '@/lib/translate'
import type { FirewallRuleset } from '@/types/firewallRulesets'

interface Props {
	/** The ruleset to change, or null to create one. */
	ruleset: FirewallRuleset | null
	/** Names for known addresses, such as the team's WireGuard VPN devices. */
	names: Record<string, string>
	save: (title: string, rules: FirewallRules, name?: string) => Promise<void>
}

const props = defineProps<Props>()
const emit = defineEmits<{ saved: [] }>()
const open = defineModel<boolean>({ required: true })

const title = ref('')
const rules = ref<FirewallRules>({ inbound: [], outbound: [] })
const revision = ref(0)
const hasIncomplete = ref(false)
const busy = ref(false)
const { message: error, run } = useLatestFailure(
	__("The ruleset couldn't be saved."),
	[open, title, hasIncomplete, () => JSON.stringify(rules.value)],
)

// A new ruleset starts from the web server rules, the same as a new server.
watch(open, (isOpen) => {
	if (!isOpen) return

	title.value = props.ruleset?.title ?? ''
	rules.value = JSON.parse(
		JSON.stringify(props.ruleset?.rules ?? PRESETS[0].rules),
	)
	hasIncomplete.value = false
	revision.value++
})

const problem = computed(() => {
	if (hasIncomplete.value)
		return __('Press Enter to add the address you typed, or clear it.')
	return (
		getRulesError(rules.value.inbound) || getRulesError(rules.value.outbound)
	)
})

async function submit(): Promise<void> {
	busy.value = true
	const saved = await run(() =>
		props.save(title.value.trim(), rules.value, props.ruleset?.name),
	)
	busy.value = false
	if (!saved) return

	open.value = false
	emit('saved')
}
</script>

<template>
	<Dialog
		v-model="open"
		:title="ruleset ? __('Edit ruleset') : __('New ruleset')"
		size="3xl"
	>
		<div class="flex h-[min(35rem,calc(100vh-9rem))] flex-col gap-5">
			<p v-if="ruleset?.server_count" class="text-p-sm text-ink-gray-6">
				{{ __('Saving changes the firewall of every server that uses this ruleset.') }}
			</p>
			<Alert
				v-if="error"
				theme="red"
				:title="__('Couldn\'t save the ruleset')"
				:description="error"
			/>
			<FormControl
				v-model="title"
				autofocus
				:label="__('Name')"
				:placeholder="__('Web servers')"
			/>
			<DialogScrollList class="flex-1" fill>
				<FirewallRulesEditor
					:rules="rules"
					:disabled="busy"
					:names="names"
					:revision="revision"
					@update="rules = $event"
					@invalid="hasIncomplete = $event"
				/>
			</DialogScrollList>
			<p v-if="problem" class="text-p-sm text-ink-red-6" role="alert">
				{{ problem }}
			</p>
			<div class="flex justify-end gap-2">
				<Button :label="__('Cancel')" :disabled="busy" @click="open = false" />
				<Button
					:label="ruleset ? __('Save ruleset') : __('Create ruleset')"
					variant="solid"
					:loading="busy"
					:disabled="!title.trim() || !!problem"
					@click="submit"
				/>
			</div>
		</div>
	</Dialog>
</template>
