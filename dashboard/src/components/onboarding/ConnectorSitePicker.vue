<script setup lang="ts">
import { Button, Dropdown, LoadingIndicator, TextInput } from 'frappe-ui'
import { computed, onMounted, onScopeDispose, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { API } from '@/api/methods'
import AuthErrorMessage from '@/components/auth/AuthErrorMessage.vue'
import ProductLogo from '@/components/auth/ProductLogo.vue'
import { useAuth } from '@/composables/useAuth'
import { useSession } from '@/composables/useSession'
import {
	frappeErrorMessage,
	getFrappe,
	methodUrl,
	postFrappe,
	queryString,
} from '@/lib/auth'
import type { ConnectorSite, TrialSiteState } from '@/types/api'

interface ConnectorSitePickerProps {
	product: string
	returnTo: string
}

const props = defineProps<ConnectorSitePickerProps>()
const emit = defineEmits<{ empty: [] }>()

// A sleeping site wakes before it can mint a login, so a pending login is retried for about a minute.
const LOGIN_RETRY_MS = 2000
const LOGIN_RETRIES = 30
const SEARCH_FROM = 6
const CLIENTS: Record<string, string> = { chatgpt: 'ChatGPT', claude: 'Claude' }

const route = useRoute()
const { currentUser } = useAuth()
const { teams, activeTeam } = useSession()
const client = CLIENTS[queryString(route.query.utm_source)] ?? 'your AI app'
const team = ref(activeTeam.value)
const sites = ref<ConnectorSite[]>([])
const selected = ref('')
const query = ref('')
const loading = ref(true)
const connecting = ref(false)
const opening = ref<ConnectorSite | null>(null)
const error = ref('')
let retries = 0
let timer: ReturnType<typeof setTimeout> | undefined
onScopeDispose(() => clearTimeout(timer))

const teamLabel = computed(
	() => teams.value.find((t) => t.name === team.value)?.label ?? '',
)
const teamOptions = computed(() =>
	teams.value.map((t) => ({
		label: t.label,
		icon: t.name === team.value ? 'lucide-check' : undefined,
		onClick: () => (team.value = t.name),
	})),
)
const matches = computed(() => {
	const words = query.value.trim().toLowerCase()
	return sites.value.filter(
		(site) =>
			!words ||
			[site.title, site.url, site.region]
				.join(' ')
				.toLowerCase()
				.includes(words),
	)
})
const chosen = computed(() =>
	sites.value.find((site) => site.name === selected.value),
)

watch(matches, (list) => {
	if (!list.some((site) => site.name === selected.value))
		selected.value = list[0]?.name ?? ''
})
watch(team, () => {
	query.value = ''
	void loadSites()
})
onMounted(async () => {
	await loadSites()
	if (!sites.value.length) emit('empty')
})

async function loadSites() {
	loading.value = true
	error.value = ''
	try {
		sites.value = await getFrappe<ConnectorSite[]>(
			methodUrl(API.connectorSites),
			{ team: team.value || undefined },
		)
	} catch (exception) {
		sites.value = []
		error.value = frappeErrorMessage(exception, 'Could not load your sites.')
	} finally {
		loading.value = false
	}
}

function address(site: ConnectorSite) {
	return site.url.replace(/^https?:\/\//, '')
}

function connect() {
	if (!chosen.value || connecting.value) return
	connecting.value = true
	error.value = ''
	retries = 0
	void signIn(chosen.value)
}

async function signIn(site: ConnectorSite) {
	try {
		const state = await postFrappe<TrialSiteState>(methodUrl(API.loginSite), {
			name: site.name,
			product: props.product,
			return_to: props.returnTo,
		})
		if (state.login_url) return open(site, state.login_url)
		if (state.login_pending && retries++ < LOGIN_RETRIES)
			return void (timer = setTimeout(() => signIn(site), LOGIN_RETRY_MS))
		fail(`We could not sign you in to ${address(site)}. Try again.`)
	} catch (exception) {
		fail(frappeErrorMessage(exception, 'Could not sign you in to this site.'))
	}
}

function open(site: ConnectorSite, url: string) {
	opening.value = site
	window.location.assign(url)
}

function fail(message: string) {
	error.value = message
	connecting.value = false
}
</script>

<template>
	<div
		v-if="opening"
		class="flex flex-col items-center pt-8 text-center"
		aria-live="polite"
	>
		<LoadingIndicator class="size-5 text-ink-gray-5" />
		<h1 class="mt-6 text-xl-semibold text-ink-gray-9">
			Opening {{ opening.title || address(opening) }}
		</h1>
		<p class="mt-2 text-p-base text-ink-gray-5">
			Signing you in to
			<span class="text-ink-gray-7">{{ address(opening) }}</span>. You'll be
			back in {{ client }} in a moment.
		</p>
	</div>
	<template v-else>
		<h1 class="flex items-center gap-2 text-2xl-semibold text-ink-gray-9">
			<ProductLogo />
			Connect {{ client }} to a site
		</h1>
		<p class="mt-2 text-p-base text-ink-gray-5">
			{{ client === 'your AI app' ? 'It' : client }}
			gets the same access you have on the site you pick.
		</p>

		<div class="mt-6 flex items-center gap-3">
			<TextInput
				v-if="sites.length >= SEARCH_FROM"
				v-model="query"
				class="flex-1"
				size="md"
				placeholder="Find a site"
			>
				<template #prefix>
					<span class="lucide-search size-4 text-ink-gray-5" />
				</template>
			</TextInput>
			<Dropdown v-if="teams.length > 1" :options="teamOptions">
				<button
					type="button"
					class="inline-flex items-center gap-1.5 text-sm text-ink-gray-7 hover:text-ink-gray-9"
				>
					<span class="lucide-users size-3.5 text-ink-gray-5" />
					{{ teamLabel }}
					<span class="lucide-chevrons-up-down size-3.5 text-ink-gray-4" />
				</button>
			</Dropdown>
		</div>

		<div
			v-if="loading"
			class="flex justify-center py-10"
			aria-busy="true"
			aria-label="Loading sites"
		>
			<LoadingIndicator class="size-5 text-ink-gray-5" />
		</div>
		<ul
			v-else
			role="radiogroup"
			:aria-label="`Site for ${client}`"
			class="-mx-2 mt-3 max-h-[300px] overflow-y-auto"
		>
			<li v-for="site in matches" :key="site.name">
				<button
					type="button"
					role="radio"
					:aria-checked="selected === site.name"
					class="group flex w-full items-center gap-3 rounded-7 px-2 py-2 text-start focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-4 active:scale-[.985]"
					:disabled="connecting"
					@click="selected = site.name"
					@dblclick="connect"
				>
					<span class="flex min-w-0 flex-1 flex-col">
						<span
							class="truncate text-base-medium transition-colors"
							:class="
								selected === site.name
									? 'text-ink-gray-9'
									: 'text-ink-gray-6 group-hover:text-ink-gray-8'
							"
							>{{ site.title || address(site) }}</span
						>
						<span class="truncate text-p-sm text-ink-gray-5"
							>{{ address(site) }}</span
						>
					</span>
					<span v-if="site.region" class="shrink-0 text-sm text-ink-gray-5"
						>{{ site.region }}</span
					>
					<span
						class="lucide-check size-4 shrink-0 text-ink-gray-8 transition-opacity"
						:class="selected === site.name ? 'opacity-100' : 'opacity-0'"
					/>
				</button>
			</li>
			<li v-if="!matches.length" class="px-2 py-6 text-p-sm text-ink-gray-5">
				{{ query
						? `No site matches "${query}".`
						: `${teamLabel} has no site you can sign in to.` }}
			</li>
		</ul>

		<div class="mt-6 flex flex-col gap-2">
			<p class="text-p-sm text-ink-gray-5">
				Signed in as <span class="text-ink-gray-7">{{ currentUser }}</span>
			</p>
			<Button
				variant="solid"
				size="md"
				class="w-full"
				:label="
					chosen ? `Connect ${chosen.title || address(chosen)}` : 'Pick a site'
				"
				:disabled="!chosen"
				:loading="connecting"
				@click="connect"
			/>
			<AuthErrorMessage
				v-if="error"
				:message="error"
				page="Connect a site"
				:context="{ Product: product }"
			/>
		</div>
	</template>
</template>
