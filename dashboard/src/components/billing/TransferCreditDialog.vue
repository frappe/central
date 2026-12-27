<script setup lang="ts">
import { Alert, Button, Dialog, Textarea, TextInput } from 'frappe-ui'
import { watch } from 'vue'
import { useTransferCreditForm } from '@/composables/useTransferCreditForm'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

const open = defineModel<boolean>({ default: false })
const emit = defineEmits<{ done: [] }>()

const {
	toTeam,
	amount,
	reason,
	formError,
	transferable,
	neededByServers,
	currency,
	needsApproval,
	canSubmit,
	submitLabel,
	submitting,
	reset,
	submit,
} = useTransferCreditForm()

watch(open, (isOpen) => isOpen && reset())

async function requestTransfer(): Promise<void> {
	if (!(await submit())) return
	open.value = false
	emit('done')
}
</script>

<template>
	<Dialog v-model="open" :title="__('Transfer credit')">
		<template #default>
			<div class="space-y-4">
				<Alert
					v-if="formError"
					theme="red"
					:title="__('Couldn\'t request the transfer')"
					:description="formError"
				/>
				<TextInput
					v-model="toTeam"
					:label="__('To team')"
					:placeholder="__('TEAM-00042')"
					:description="__('Find the ID in the other team\'s settings')"
					autofocus
				/>
				<TextInput
					v-model="amount"
					type="number"
					min="0"
					:label="__('Amount')"
					:description="
						__('Up to {0} of paid credit', [money(transferable, currency)])
					"
				>
					<template #suffix>
						<span class="text-sm text-ink-gray-5">{{ currency }}</span>
					</template>
				</TextInput>
				<p v-if="neededByServers > 0" class="text-p-sm text-ink-gray-5">
					{{ __(
							'Your servers and services need the other {0}. Add a payment method to transfer more.',
							[money(neededByServers, currency)],
						) }}
				</p>
				<Textarea
					v-model="reason"
					:label="__('Reason')"
					:placeholder="__('Settling the April invoice')"
					:rows="2"
				/>
				<p
					v-if="needsApproval"
					class="flex items-center gap-1.5 text-p-sm text-ink-amber-7"
				>
					<span
						class="lucide-shield-check size-4 shrink-0"
						aria-hidden="true"
					/>
					{{ __('Needs approval from support, up to 2 working days') }}
				</p>
			</div>
		</template>
		<template #actions>
			<div class="flex items-center justify-between gap-3">
				<p class="text-p-sm text-ink-gray-5">
					{{ __('Either team can object for 3 days') }}
				</p>
				<div class="flex shrink-0 gap-2">
					<Button :label="__('Cancel')" @click="open = false" />
					<Button
						variant="solid"
						:label="submitLabel"
						:loading="submitting"
						:disabled="!canSubmit"
						@click="requestTransfer"
					/>
				</div>
			</div>
		</template>
	</Dialog>
</template>
