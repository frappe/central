<script setup lang="ts">
import {
	Alert,
	Button,
	Checkbox,
	Dialog,
	FormControl,
	ScrollArea,
} from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import CopyButton from '@/components/common/CopyButton.vue'
import TranslatedText from '@/components/common/TranslatedText.vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { __ } from '@/lib/translate'
import {
	generateKeyPair,
	isWireGuardKey,
	type KeyPair,
	WIREGUARD_DOCS_URL,
} from '@/lib/wireguard'
import type { WireGuardDevice, WireGuardRegion } from '@/types/wireguard'

interface Props {
	regions: WireGuardRegion[]
	save: (
		region: string,
		title: string,
		publicKey: string,
	) => Promise<WireGuardDevice>
}

const props = defineProps<Props>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{
	/** The private key is empty when the member brought their own key pair. */
	added: [device: WireGuardDevice, privateKey: string]
}>()

const title = ref('')
const region = ref('')
const hasOwnKey = ref(false)
const publicKey = ref('')
const busy = ref(false)
// lives only while the dialog is open and never leaves the browser
const generatedKey = ref<KeyPair | null>(null)
// Not on hasOwnKey: the browser key check turns it on together with its message,
// so only a customer toggle of the checkbox clears.
const {
	message: error,
	clear,
	run,
	fail,
} = useLatestFailure("The device couldn't be added.", [
	open,
	title,
	region,
	publicKey,
])

const regionOptions = computed(() =>
	props.regions.map((entry) => ({
		label: entry.display_name || entry.name,
		value: entry.name,
	})),
)
const keyProblem = computed(() =>
	hasOwnKey.value && publicKey.value.trim() && !isWireGuardKey(publicKey.value)
		? 'A WireGuard public key has 44 characters and ends with =.'
		: '',
)
const canSave = computed(
	() =>
		!!title.value.trim() &&
		!!region.value &&
		(!hasOwnKey.value || (!!publicKey.value.trim() && !keyProblem.value)),
)

watch(open, (value) => {
	generatedKey.value = null
	if (!value) return

	title.value = ''
	region.value = props.regions.length === 1 ? props.regions[0].name : ''
	hasOwnKey.value = false
	publicKey.value = ''
})

async function getPublicKey(): Promise<string | null> {
	if (hasOwnKey.value) return publicKey.value.trim()

	generatedKey.value ??= await generateKeyPair()
	if (!generatedKey.value) {
		hasOwnKey.value = true
		fail("This browser can't make WireGuard keys. Paste a public key instead.")
		return null
	}
	return generatedKey.value.publicKey
}

async function submit(): Promise<void> {
	if (busy.value || !canSave.value) return
	busy.value = true
	let device: WireGuardDevice | undefined
	// generatedKey stays after a failure: the request may have reached the gateway before it failed
	await run(async () => {
		const key = await getPublicKey()
		if (key) device = await props.save(region.value, title.value.trim(), key)
	})
	busy.value = false

	// a team switch closes the dialog, and the device then belongs to the old team
	if (!device || !open.value) return
	emit('added', device, generatedKey.value?.privateKey ?? '')
	open.value = false
}

const addDeviceErrorTitle = __("Couldn't add the device")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Add WireGuard VPN device')"
		size="xl"
		:dismissible="!busy"
	>
		<div class="flex flex-col gap-5">
			<p class="text-p-sm text-ink-gray-6">
				{{ __('The device reaches the servers in one region that have WireGuard VPN on.') }}
			</p>
			<Alert
				theme="amber"
				:title="__('Your servers can reach this device too')"
			>
				<template #description>
					{{ __('The tunnel works both ways. Servers with WireGuard VPN on can connect to any open port on this device. Turn on its firewall before you connect, most of all on a server or another machine that stays connected.') }}
					<a
						:href="`${WIREGUARD_DOCS_URL}#protect-the-device`"
						target="_blank"
						rel="noopener"
						class="text-p-sm-medium underline"
						>{{ __('Read how to protect the device') }}</a
					>
				</template>
			</Alert>
			<Alert
				v-if="error"
				theme="red"
				:title="addDeviceErrorTitle"
				:description="error"
			/>
			<div v-if="error && generatedKey" class="flex flex-col gap-2">
				<p class="text-p-sm-medium text-ink-gray-8">
					{{ __('Save your private key') }}
				</p>
				<p class="text-p-sm text-ink-gray-6">
					{{ __('If the device was created, close this dialog, open its settings, and paste this key.') }}
				</p>
				<div class="relative">
					<ScrollArea
						orientation="both"
						class="rounded-6 bg-surface-gray-1"
						viewport-class="max-h-40"
					>
						<pre
							class="p-3 pr-12 font-mono text-sm text-ink-gray-8"
						>{{ generatedKey.privateKey }}</pre>
					</ScrollArea>
					<CopyButton
						class="absolute right-2 top-2"
						size="sm"
						:text="generatedKey.privateKey"
						:label="__('Copy private key')"
					/>
				</div>
			</div>
			<FormControl
				v-model="title"
				autofocus
				:label="__('Name')"
				:placeholder="__('Work laptop')"
			/>
			<FormControl
				v-model="region"
				type="select"
				:label="__('Region')"
				:options="regionOptions"
			/>
			<Checkbox
				v-model="hasOwnKey"
				:label="__('I have my own key pair')"
				@update:model-value="clear"
			/>
			<template v-if="hasOwnKey">
				<FormControl
					v-model="publicKey"
					:label="__('Public key')"
					:placeholder="__('Paste your public key')"
					:aria-invalid="!!keyProblem"
				/>
				<p v-if="keyProblem" class="text-p-sm text-ink-red-6">
					{{ keyProblem }}
				</p>
				<p v-else class="text-p-sm text-ink-gray-5">
					<TranslatedText
						:text="__('Run {0} and paste the output. Never paste the private key.')"
					>
						<template #0>
							<code class="font-mono text-ink-gray-7"
								>umask 077; wg genkey > private.key; wg pubkey &lt; private.key</code
							>
						</template>
					</TranslatedText>
				</p>
			</template>
			<p v-else class="text-p-sm text-ink-gray-5">
				{{ __('Your browser makes the key pair. Only the public key is sent to Frappe Cloud.') }}
			</p>
		</div>

		<template #actions>
			<div class="flex justify-end gap-2">
				<Button :label="__('Cancel')" :disabled="busy" @click="open = false" />
				<Button
					:label="__('Add device')"
					variant="solid"
					:loading="busy"
					:disabled="!canSave"
					@click="submit"
				/>
			</div>
		</template>
	</Dialog>
</template>
