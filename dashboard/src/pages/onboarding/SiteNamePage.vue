<script setup lang="ts">
import { Button, LoadingIndicator, TextInput } from 'frappe-ui'
import { nextTick, onMounted, onScopeDispose, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { API } from '@/api/methods'
import AuthErrorMessage from '@/components/auth/AuthErrorMessage.vue'
import AuthShell from '@/components/auth/AuthShell.vue'
import ProductLogo from '@/components/auth/ProductLogo.vue'
import SignedInAs from '@/components/auth/SignedInAs.vue'
import ConnectorSitePicker from '@/components/onboarding/ConnectorSitePicker.vue'
import OpenTrialCard from '@/components/onboarding/OpenTrialCard.vue'
import { useOpenTrial } from '@/composables/useOpenTrial'
import { useProduct } from '@/composables/useProduct'
import { sessionReady, useSession } from '@/composables/useSession'
import { useTrialOnboarding } from '@/composables/useTrialOnboarding'
import {
	frappeErrorMessage,
	frappeErrorType,
	getFrappe,
	methodUrl,
	postFrappe,
	queryString,
} from '@/lib/auth'
import { carriedQuery } from '@/lib/authRedirect'
import { __ } from '@/lib/translate'

type CreationStatus = {
	status: string
	error: { message: string } | null
}

type Availability = {
	subdomain: string
	available: boolean
	reason: string | null
}

const route = useRoute()
const router = useRouter()
const { productKey, product } = useProduct()
const { trial: openTrial, load: loadOpenTrial } = useOpenTrial()
// One free site per owner: an open trial is offered instead of the name form.
const offerOpenTrial = ref(false)
// The form waits for the open-trial check, so it does not flash before the offer.
const isCheckingTrial = ref(true)
const { team, requestKey, prepareTeam, readStatus, resetRequestKey } =
	useTrialOnboarding()
const { activeTeamLabel } = useSession()
// A team with a payment method or a past payment buys its servers, so it gets no name form.
const isFreeTrial = ref(true)
// The page could not start: there is nothing to retry here, so it offers the console.
const loadError = ref('')
// An AI app's connector picks one of the team's sites; a team without one gets a new site instead.
const returnTo = queryString(route.query.return_to)
const hasNoConnectorSite = ref(false)
const provisioning = {
	path: '/onboarding/provisioning',
	query: carriedQuery(route.query),
}
const subdomain = ref('')
// The name filled in from the email, so the page can say it is only a suggestion.
const suggestedSubdomain = ref('')
const domain = ref('')
const checking = ref(false)
const creating = ref(false)
const availability = ref<Availability | null>(null)
const error = ref('')

let debounce: ReturnType<typeof setTimeout> | undefined

// The picker comes first and leaves the team alone; only a person with nothing to pick
// goes on to a trial, which may pick or create a team it can start a site in.
onMounted(async () => {
	await sessionReady
	if (returnTo) isCheckingTrial.value = false
	else await startTrial()
})

async function startTrialInstead() {
	hasNoConnectorSite.value = true
	isCheckingTrial.value = true
	await startTrial()
}

async function startTrial() {
	try {
		await prepareTeam()
	} catch (exception) {
		loadError.value = frappeErrorMessage(
			exception,
			'Could not set up your team.',
		)
		isCheckingTrial.value = false
		return
	}
	void loadDomain()
	await checkTrial()
}

async function checkTrial() {
	try {
		const open = await loadOpenTrial()
		if (
			open &&
			(open.state === 'Ended' || (open.product ?? '') !== productKey.value)
		) {
			offerOpenTrial.value = true
			return
		}

		const status = await readStatus()
		if (status.site?.claimed && !route.query.return_to)
			return router.replace({
				path: '/servers',
				query: { site: status.site.name },
			})
		if (
			status.site ||
			(status.creation &&
				!['Failed', 'Timed Out'].includes(status.creation.status))
		)
			return router.replace(provisioning)
		if (
			status.creation?.status === 'Failed' ||
			status.creation?.status === 'Timed Out'
		)
			resetRequestKey()
		// The open trial of this product is on another team of the owner.
		if (open) offerOpenTrial.value = true
		isFreeTrial.value = status.is_free_trial
	} catch (exception) {
		loadError.value = frappeErrorMessage(
			exception,
			'Could not find your trial.',
		)
	} finally {
		isCheckingTrial.value = false
	}
}

async function loadDomain() {
	try {
		const result = await getFrappe<{
			domain: string
			suggested_subdomain: string | null
		}>(methodUrl(API.siteDomain), {
			team: team.value || undefined,
			product: productKey.value || undefined,
		})
		domain.value = result.domain
		// A name the person already typed is theirs to keep.
		if (!subdomain.value && result.suggested_subdomain) {
			suggestedSubdomain.value = result.suggested_subdomain
			subdomain.value = result.suggested_subdomain
			await nextTick()
			const input = document.getElementById('subdomain')
			if (input === document.activeElement) selectSuggestion(input)
		}
	} catch {
		// Non-fatal: the suffix is cosmetic, and creating the site reports the same refusal.
	}
}

// Selected, so typing replaces the suggestion and the arrow keys edit it.
function selectSuggestion(input: EventTarget | null) {
	if (
		input instanceof HTMLInputElement &&
		input.value === suggestedSubdomain.value
	)
		input.select()
}

watch(subdomain, (value) => {
	availability.value = null
	error.value = ''
	clearTimeout(debounce)
	if (!value.trim()) return
	debounce = setTimeout(() => check(value.trim()), 400)
})

// The debounce timer outlives the component if the user navigates away mid-type.
onScopeDispose(() => clearTimeout(debounce))

async function check(value: string) {
	checking.value = true
	try {
		const result = await getFrappe<Availability>(
			methodUrl(API.checkSubdomain),
			{ subdomain: value, team: team.value || undefined },
		)
		// Ignore a stale response if the user kept typing — and leave `checking` alone:
		// a newer request is in flight and owns the spinner.
		if (value !== subdomain.value.trim()) return
		availability.value = result
		checking.value = false
	} catch (exception) {
		if (value !== subdomain.value.trim()) return
		error.value = frappeErrorMessage(exception, 'Could not check that name.')
		checking.value = false
	}
}

function startOver() {
	offerOpenTrial.value = false
	resetRequestKey()
}

// Central asks the region inside this call, so a refusal comes back here rather than
// stranding the customer on the waiting page.
async function requestSite(): Promise<CreationStatus> {
	const send = () =>
		postFrappe<CreationStatus>(methodUrl(API.createTrialSite), {
			subdomain: subdomain.value.trim(),
			request_key: requestKey.value,
			team: team.value || undefined,
			product: productKey.value || undefined,
		})

	try {
		return await send()
	} catch (exception) {
		if (frappeErrorType(exception) !== 'RequestKeyReusedError') throw exception
		// The saved key names an earlier request, such as a trial whose site is gone.
		resetRequestKey()
		return await send()
	}
}

async function createSite() {
	if (!availability.value?.available) return
	creating.value = true
	error.value = ''
	try {
		const result = await requestSite()
		if (result.error) {
			error.value = result.error.message
			resetRequestKey()
			creating.value = false
			return
		}
		// Central accepted this request, so the next site starts with a new key.
		resetRequestKey()
		router.push(provisioning)
	} catch (exception) {
		error.value = frappeErrorMessage(exception, 'Could not create your site.')
		creating.value = false
	}
}
</script>

<template>
	<AuthShell show-progress :step="3">
		<div
			v-if="isCheckingTrial"
			class="flex justify-center py-16"
			aria-busy="true"
			aria-label="Loading"
		>
			<LoadingIndicator class="size-5 text-ink-gray-5" />
		</div>
		<ConnectorSitePicker
			v-else-if="returnTo && !hasNoConnectorSite && !loadError"
			:product="productKey"
			:return-to="returnTo"
			@empty="startTrialInstead"
		/>
		<OpenTrialCard
			v-else-if="offerOpenTrial && openTrial"
			:trial="openTrial"
			:product-key="productKey"
			:product-title="product?.title ?? null"
			:setup-messages="product?.setup_messages ?? []"
			@start-over="startOver"
		/>
		<template v-else-if="loadError">
			<h1 class="flex items-center gap-2 text-2xl-semibold text-ink-gray-9">
				<ProductLogo />
				We could not start your site
			</h1>
			<div class="mt-4">
				<AuthErrorMessage
					:message="loadError"
					page="Name your site"
					:context="{ Product: product?.title }"
				/>
			</div>
			<Button
				class="mt-8 w-full"
				size="md"
				label="Go to Frappe Cloud"
				:route="{ path: '/servers' }"
			/>
		</template>
		<template v-else-if="!isFreeTrial">
			<h1 class="flex items-center gap-2 text-2xl-semibold text-ink-gray-9">
				<ProductLogo />
				Your team buys its servers
			</h1>
			<p class="mt-2 text-p-base text-ink-gray-5">
				Free trials are for teams with no payment method and no past payments.
				Create a server for {{ activeTeamLabel }} in the console instead.
			</p>
			<Button
				class="mt-8 w-full"
				variant="solid"
				size="md"
				label="Create a server"
				:route="{ path: '/servers/new' }"
			/>
		</template>
		<template v-else>
			<h1 class="flex items-center gap-2 text-2xl-semibold text-ink-gray-9">
				<ProductLogo />
				Name your site
			</h1>
			<p class="mt-2 text-p-base text-ink-gray-5">
				This is the web address you'll use to reach it. You can connect a custom
				domain later.
			</p>

			<form class="mt-8 space-y-4" @submit.prevent="createSite">
				<TextInput
					id="subdomain"
					v-model="subdomain"
					v-focus
					label="Site address"
					size="md"
					placeholder="yourcompany"
					:description="
						subdomain && subdomain === suggestedSubdomain
							? __('Suggested from your email. You can change it.')
							: undefined
					"
					autocomplete="off"
					autocapitalize="off"
					spellcheck="false"
					@focus="selectSuggestion($event.target)"
				>
					<template v-if="domain" #suffix>
						<span class="text-base text-ink-gray-5">.{{ domain }}</span>
					</template>
				</TextInput>

				<p v-if="checking" class="text-sm text-ink-gray-5">Checking…</p>
				<p
					v-else-if="availability && !availability.available"
					class="text-sm text-ink-red-6"
				>
					{{ availability.reason }}
				</p>
				<p v-else-if="availability?.available" class="text-sm text-ink-green-7">
					{{ domain ? `${availability.subdomain}.${domain}` : availability.subdomain }}
					is available.
				</p>

				<div class="space-y-2">
					<SignedInAs />
					<Button
						type="submit"
						variant="solid"
						size="md"
						class="w-full"
						label="Create my site"
						:loading="creating"
						:disabled="creating || !requestKey || !availability?.available"
					/>
				</div>
				<AuthErrorMessage
					v-if="error"
					:message="error"
					page="Name your site"
					:context="{ Product: product?.title }"
				/>
			</form>
		</template>
	</AuthShell>
</template>
