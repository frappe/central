<script setup lang="ts">
import { Badge, Button, dayjs, Skeleton, Tooltip } from 'frappe-ui'
import { ref } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import CreateCredentialDialog from '@/components/services/mail/CreateCredentialDialog.vue'
import type { NewMailCredential } from '@/composables/useMailAccounts'
import { formatDateTime, timeAgo } from '@/lib/datetime'
import { getErrorMessage } from '@/lib/feedback'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type {
	MailCredential,
	MailCredentialKind,
	MailCredentials,
	MintedMailCredential,
} from '@/types/mail'

interface Props {
	credentials?: MailCredentials | null
	loading: boolean
	error?: unknown
	canManage: boolean
	create: (credential: NewMailCredential) => Promise<MintedMailCredential>
	revoke: (kind: MailCredentialKind, id: string) => Promise<void>
}

const props = defineProps<Props>()

const emit = defineEmits<{
	retry: []
	minted: [credential: MintedMailCredential]
}>()

const KINDS = [
	{
		kind: 'app_password' as const,
		list: 'app_passwords' as const,
		title: __('App passwords'),
		help: __('Passwords for mail clients'),
		description: __(
			'A password for one mail client, such as a phone or a desktop app. It signs in over IMAP and SMTP.',
		),
		createLabel: __('Create app password'),
		empty: __(
			'No app passwords yet. Create one to read this mailbox in a mail client.',
		),
	},
	{
		kind: 'api_key' as const,
		list: 'api_keys' as const,
		title: __('API keys'),
		help: __('Tokens for the JMAP API'),
		description: __(
			'A Bearer token for the JMAP API, for your own apps and scripts.',
		),
		createLabel: __('Create API key'),
		empty: __('No API keys yet. Create one to send and read mail from an app.'),
	},
]

const isExpired = (credential: MailCredential): boolean =>
	!!credential.expires_at && dayjs(credential.expires_at).isBefore(dayjs())

const createKind = ref<MailCredentialKind | null>(null)

interface RevokeTarget {
	kind: MailCredentialKind
	credential: MailCredential
}

const revokeTarget = ref<RevokeTarget | null>(null)
const busy = ref(false)
const actionError = ref('')

const revoke = async (target: RevokeTarget): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.revoke(target.kind, target.credential.id)
		revokeTarget.value = null
	} catch (e) {
		actionError.value = getErrorMessage(e, __("It couldn't be revoked."))
	} finally {
		busy.value = false
	}
}
</script>

<template>
	<SettingsSection
		v-for="section in KINDS"
		:key="section.kind"
		:title="section.title"
		:help="section.help"
		:description="section.description"
		:aria-busy="loading"
	>
		<template v-if="canManage" #actions>
			<Button
				icon-left="lucide-plus"
				:label="section.createLabel"
				@click="createKind = section.kind"
			/>
		</template>

		<Skeleton v-if="loading" class="h-9 rounded-4" />

		<div
			v-else-if="error && !credentials"
			class="flex items-center justify-between gap-3 text-sm text-ink-gray-5"
		>
			{{ getErrorMessage(error, __("Couldn't load.")) }}
			<Button
				variant="ghost"
				size="sm"
				:label="__('Retry')"
				@click="emit('retry')"
			/>
		</div>

		<p
			v-else-if="!credentials?.[section.list].length"
			class="rounded-5 border border-dashed border-outline-gray-2 px-4 py-3 text-p-sm text-ink-gray-6"
		>
			{{ section.empty }}
		</p>

		<table v-else class="w-full border-separate border-spacing-0 text-left">
			<thead>
				<tr class="text-sm text-ink-gray-5">
					<th scope="col" class="pb-2 font-normal">{{ __('Name') }}</th>
					<th scope="col" class="hidden w-1/4 pb-2 font-normal sm:table-cell">
						{{ __('Created') }}
					</th>
					<th scope="col" class="w-1/4 pb-2 font-normal">
						{{ __('Expires') }}
					</th>
					<th scope="col" class="w-20 pb-2">
						<span class="sr-only">{{ __('Actions') }}</span>
					</th>
				</tr>
			</thead>

			<tbody>
				<tr
					v-for="credential in credentials[section.list]"
					:key="credential.id"
				>
					<td
						class="border-t border-outline-gray-1 py-2.5 pr-3 text-base-medium text-ink-gray-9"
					>
						{{ credential.description }}
						<p
							v-if="credential.allowed_ips.length"
							class="text-p-sm text-ink-gray-6"
						>
							{{ __('Works only from {0}', [credential.allowed_ips.join(', ')]) }}
						</p>
					</td>
					<td
						class="hidden border-t border-outline-gray-1 py-2.5 pr-3 text-sm text-ink-gray-6 sm:table-cell"
					>
						<Tooltip :text="formatDateTime(credential.created_at)">
							<span>{{ timeAgo(credential.created_at) }}</span>
						</Tooltip>
					</td>
					<td
						class="border-t border-outline-gray-1 py-2.5 pr-3 text-sm text-ink-gray-6"
					>
						<Badge
							v-if="isExpired(credential)"
							theme="red"
							:label="__('Expired')"
						/>
						<template v-else-if="credential.expires_at">
							{{ formatDate(credential.expires_at) }}
						</template>
						<template v-else>{{ __('Never') }}</template>
					</td>
					<td class="border-t border-outline-gray-1 py-2.5 text-right">
						<!-- A label prop would replace the accessible name that names the credential. -->
						<Button
							v-if="canManage"
							variant="ghost"
							:aria-label="__('Revoke {0}', [credential.description])"
							@click="revokeTarget = { kind: section.kind, credential }"
						>
							{{ __('Revoke') }}
						</Button>
					</td>
				</tr>
			</tbody>
		</table>
	</SettingsSection>

	<CreateCredentialDialog
		v-model="createKind"
		:create="create"
		@minted="emit('minted', $event)"
	/>

	<ConfirmDialog
		v-model:target="revokeTarget"
		:title="__('Revoke credential')"
		:confirm-label="__('Revoke')"
		theme="red"
		size="md"
		:loading="busy"
		:error="actionError"
		@confirm="revoke"
		@after-leave="actionError = ''"
	>
		<p v-if="revokeTarget" class="text-p-base text-ink-gray-7">
			{{ __('Revoke {0}? Anything that signs in with it stops working at once.', [revokeTarget.credential.description]) }}
		</p>
	</ConfirmDialog>
</template>
