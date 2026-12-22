<script setup lang="ts">
import { Alert, Button, Dialog } from 'frappe-ui'
import { computed } from 'vue'
import CodeBlock from '@/components/common/CodeBlock.vue'
import CopyableValue from '@/components/common/CopyableValue.vue'
import MailClientSettings from '@/components/services/mail/MailClientSettings.vue'
import { __ } from '@/lib/translate'
import type { MintedMailCredential } from '@/types/mail'

interface Props {
	/** The host of the region's mail server. */
	hostname?: string | null
	jmapUrl?: string | null
}

const props = defineProps<Props>()
/** A credential that was just created. Null closes the dialog. */
const minted = defineModel<MintedMailCredential | null>({ required: true })

const isAppPassword = computed(() => minted.value?.kind === 'app_password')

const secretLabel = computed(() =>
	isAppPassword.value ? __('App password') : __('API key'),
)

// The JMAP session lists the account and the URLs of every other call. The server redirects
// the well-known URL to it, so curl must follow the redirect.
const sessionRequest = computed(() =>
	props.jmapUrl && minted.value
		? `curl -L ${props.jmapUrl}/.well-known/jmap \\\n  -H "Authorization: Bearer ${minted.value.secret}"`
		: '',
)
</script>

<template>
	<Dialog
		:model-value="!!minted"
		:title="minted ? `${secretLabel} · ${minted.description}` : ''"
		size="2xl"
		@update:model-value="(open: boolean) => !open && (minted = null)"
	>
		<div v-if="minted" class="space-y-5">
			<Alert
				theme="amber"
				:title="__('This is shown only once')"
				:description="__('Copy it somewhere safe. If you lose it, revoke it and create another.')"
			/>

			<div>
				<p class="mb-1 text-p-sm-medium text-ink-gray-7">{{ secretLabel }}</p>
				<CopyableValue :value="minted.secret" :label="secretLabel" block />
			</div>

			<div v-if="isAppPassword && hostname" class="space-y-2">
				<p class="text-p-sm-medium text-ink-gray-7">
					{{ __('Set up a mail client') }}
				</p>
				<MailClientSettings
					:hostname="hostname"
					:jmap-url="jmapUrl"
					:username="minted.email"
				/>
			</div>

			<div v-else-if="sessionRequest" class="space-y-2">
				<p class="text-p-sm-medium text-ink-gray-7">
					{{ __('Check that it works') }}
				</p>
				<CodeBlock :code="sessionRequest" />
			</div>
		</div>

		<div class="mt-6 flex justify-end">
			<Button variant="solid" :label="__('Done')" @click="minted = null" />
		</div>
	</Dialog>
</template>
