<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import type { SupportAccess } from '@/composables/useSupportAccess'
import { useSupportAccessAnswer } from '@/composables/useSupportAccessAnswer'
import { formatDateTime } from '@/lib/datetime'
import { __ } from '@/lib/translate'

interface Props {
	rows: SupportAccess[]
	serverTitle: string
}

const props = defineProps<Props>()

const {
	target,
	kind,
	targetLabel,
	confirming,
	confirmError,
	declining,
	ask,
	confirm,
	decline,
} = useSupportAccessAnswer()

const dialog = computed(() => {
	const site = target.value?.site
	if (kind.value === 'accept') {
		return {
			title: __('Allow support access?'),
			message: site
				? __(
						'Support can access {0} for 7 days: every site on it, Pilot and a root terminal. They can also sign in to {1} as Administrator.',
						[targetLabel.value, site],
					)
				: __(
						'Support can access {0} for 7 days: every site on it, Pilot and a root terminal.',
						[targetLabel.value],
					),
			label: __('Allow'),
			done: __('Support access allowed'),
		}
	}

	return {
		title: __('End support access?'),
		message: site
			? __(
					'Support can no longer access {0} or sign in to {1}. Ask on the ticket if they still need access.',
					[targetLabel.value, site],
				)
			: __(
					'Support can no longer access {0}. Ask on the ticket if they still need access.',
					[targetLabel.value],
				),
		label: __('Revoke'),
		done: __('Support access ended'),
	}
})
</script>

<template>
	<SettingsSection
		v-for="access in rows"
		:key="access.name"
		:title="
			access.status === 'Pending'
				? __('Support access request')
				: __('Support access')
		"
	>
		<template #description>
			<template v-if="access.status === 'Pending'">
				{{ access.site
					? __('Support asks to access {0} for ticket #{1}: every site on it, Pilot and a root terminal. They can also sign in to {2} as Administrator.', [
							props.serverTitle,
							access.ticket,
							access.site,
						])
					: __('Support asks to access {0} for ticket #{1}: every site on it, Pilot and a root terminal.', [
							props.serverTitle,
							access.ticket,
						]) }}
			</template>
			<template v-else>
				{{ access.site
					? __('Support can access {0} until {1}, and sign in to {2} as Administrator.', [
							props.serverTitle,
							formatDateTime(access.access_allowed_till ?? ''),
							access.site,
						])
					: __('Support can access {0} until {1}: every site on it, Pilot and a root terminal.', [
							props.serverTitle,
							formatDateTime(access.access_allowed_till ?? ''),
						]) }}
			</template>
		</template>
		<template v-if="access.can_answer" #actions>
			<div v-if="access.status === 'Pending'" class="flex gap-2">
				<Button
					:label="__('Decline')"
					:loading="declining === access.name"
					@click="decline(access)"
				/>
				<Button
					variant="solid"
					:label="__('Allow')"
					@click="ask(access, 'accept', props.serverTitle)"
				/>
			</div>
			<Button
				v-else
				:label="__('Revoke')"
				@click="ask(access, 'revoke', props.serverTitle)"
			/>
		</template>
	</SettingsSection>

	<ConfirmDialog
		v-model:target="target"
		:title="dialog.title"
		:message="dialog.message"
		:confirm-label="dialog.label"
		:theme="kind === 'revoke' ? 'red' : 'amber'"
		:loading="confirming"
		:error="confirmError"
		@confirm="confirm(dialog.done)"
		@after-leave="confirmError = ''"
	/>
</template>
