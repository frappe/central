<script setup lang="ts">
import { Button } from 'frappe-ui'
import { renderSVG } from 'uqr'
import { nextTick, ref } from 'vue'
import type { RouteLocationRaw } from 'vue-router'
import AuthErrorMessage from '@/components/auth/AuthErrorMessage.vue'
import CopyableValue from '@/components/common/CopyableValue.vue'
import OtpInput from '@/components/common/OtpInput.vue'
import {
	type SignedIn,
	type TwoFactorChallenge,
	useEmailSignIn,
} from '@/composables/useEmailSignIn'
import { frappeErrorMessage } from '@/lib/auth'
import { __ } from '@/lib/translate'

interface TwoFactorFormProps {
	challenge: TwoFactorChallenge
	/** The sign-in page, for a challenge that expired. */
	backTo: RouteLocationRaw
}

const props = defineProps<TwoFactorFormProps>()
const emit = defineEmits<{ signedIn: [signedIn: SignedIn] }>()

const { verifyTwoFactor } = useEmailSignIn()

const code = ref('')
const otpInput = ref<InstanceType<typeof OtpInput> | null>(null)
const loading = ref(false)
const error = ref('')

const setupUri = props.challenge.setup_uri
const qrCode = setupUri
	? `data:image/svg+xml;utf8,${encodeURIComponent(renderSVG(setupUri))}`
	: ''
const setupKey = setupUri
	? (new URL(setupUri).searchParams.get('secret') ?? '')
	: ''

async function verify() {
	if (loading.value || code.value.length !== 6) return

	loading.value = true
	error.value = ''
	try {
		// The page leaves next, so the form stays in its loading state.
		emit('signedIn', await verifyTwoFactor(props.challenge.token, code.value))
	} catch (exception) {
		error.value = frappeErrorMessage(exception, __('That code did not work.'))
		code.value = ''
		loading.value = false
		nextTick(() => otpInput.value?.focus())
	}
}
</script>

<template>
	<template v-if="setupUri">
		<h1 class="text-xl-semibold text-ink-gray-9">
			{{ __('Set up two-factor authentication') }}
		</h1>
		<p class="mt-1 text-p-base text-ink-gray-5">
			{{ __(
					'Your account needs a second step to sign in. Scan this code with an authenticator app, such as Google Authenticator or 1Password, then enter the 6 digits it shows.',
				) }}
		</p>
		<img
			:src="qrCode"
			:alt="__('QR code for your authenticator app')"
			class="mx-auto mt-6 size-48 rounded-6 bg-white p-2"
		/>
		<div class="mt-4 space-y-1.5">
			<p class="text-p-sm text-ink-gray-6">
				{{ __("Can't scan it? Enter this key in the app.") }}
			</p>
			<CopyableValue :value="setupKey" :label="__('Setup key')" block />
		</div>
	</template>

	<template v-else>
		<h1 class="text-xl-semibold text-ink-gray-9">
			{{ __('Enter your authenticator code') }}
		</h1>
		<p class="mt-1 text-p-base text-ink-gray-5">
			{{ __('Open your authenticator app and enter the 6-digit code.') }}
		</p>
	</template>

	<form class="mt-6 space-y-4" @submit.prevent="verify">
		<OtpInput
			ref="otpInput"
			v-model="code"
			:label="__('Authenticator code')"
			:disabled="loading"
			autofocus
			@complete="verify"
		/>
		<AuthErrorMessage
			v-if="error"
			:message="error"
			page="Two-factor authentication"
		/>
		<Button
			type="submit"
			variant="solid"
			size="md"
			class="w-full"
			:loading="loading"
			:disabled="code.length !== 6"
		>
			{{ __('Continue') }}
		</Button>
	</form>

	<div class="mt-6 space-y-3 text-p-sm">
		<p v-if="!setupUri" class="text-ink-gray-6">
			{{ __('Lost your device? Ask a Frappe Cloud admin to reset it.') }}
		</p>
		<RouterLink
			class="text-p-sm-medium text-ink-gray-8 hover:text-ink-gray-9"
			:to="backTo"
		>
			{{ __('Start again') }}
		</RouterLink>
	</div>
</template>
