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
}

defineProps<Props>()

const {
	target,
	kind,
	site,
	confirming,
	confirmError,
	declining,
	ask,
	confirm,
	decline,
} = useSupportAccessAnswer()

const dialog = computed(() =>
	kind.value === 'accept'
		? {
				title: __('Allow support to sign in?'),
				message: __(
					'Support can sign in to {0} as Administrator for 7 days, and open its server: every site on it, Pilot and a root terminal.',
					[site.value],
				),
				label: __('Allow'),
				done: __('Support access allowed'),
			}
		: {
				title: __('End support access?'),
				message: __(
					'Support can no longer sign in to {0} or open its server. Ask on the ticket if they still need access.',
					[site.value],
				),
				label: __('Revoke'),
				done: __('Support access ended'),
			},
)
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
				{{ __('Support asks to sign in to {0} for ticket #{1}, and to open this server: every site on it, Pilot and a root terminal.', [
						access.site,
						access.ticket,
					]) }}
			</template>
			<template v-else>
				{{ __('Support can sign in to {0} until {1}, and open this server: every site on it, Pilot and a root terminal.', [
						access.site,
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
					@click="ask(access, 'accept')"
				/>
			</div>
			<Button v-else :label="__('Revoke')" @click="ask(access, 'revoke')" />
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
