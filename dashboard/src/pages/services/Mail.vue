<script setup lang="ts">
import { Alert, Button, ScrollArea, Select, Skeleton } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import EmptyState from '@/components/common/EmptyState.vue'
import EnableMailDialog from '@/components/services/mail/EnableMailDialog.vue'
import MailTenantView from '@/components/services/mail/MailTenantView.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'
import { useCapabilities } from '@/composables/useCapabilities'
import { mailRegionLabel, useMail } from '@/composables/useMail'
import { useSupport } from '@/composables/useSupport'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'

const route = useRoute()
const router = useRouter()
const { canManageMail } = useCapabilities()
const {
	tenants,
	regions,
	openRegions,
	unavailable,
	loading,
	error,
	reload,
	enableMail,
} = useMail()
const { hasSupport, openSupport } = useSupport()
useBreadcrumbs().setBreadcrumbs([{ label: __('Mail') }])

// The page shows one region at a time, named in the URL so a link opens the same one.
const tenant = computed(
	() =>
		tenants.value.find((item) => item.mail_region === route.query.region) ??
		tenants.value[0],
)
const region = computed({
	get: () => tenant.value?.mail_region ?? '',
	set: (value: string) => {
		router.replace({ query: { region: value } })
	},
})
const regionOptions = computed(() =>
	tenants.value.map((item) => ({
		label: mailRegionLabel(item.mail_region),
		value: item.mail_region,
	})),
)

const enableOpen = ref(false)
const canEnable = computed(
	() => canManageMail.value && openRegions.value.length > 0,
)

const finishing = ref(false)
const finishError = ref('')
const finishSetup = async (): Promise<void> => {
	finishing.value = true
	finishError.value = ''
	try {
		await enableMail(region.value)
	} catch (e) {
		finishError.value = getErrorMessage(e, __('Try again in a few minutes.'))
	} finally {
		finishing.value = false
	}
}
</script>

<template>
	<ScrollArea class="h-full">
		<Teleport v-if="tenant" defer to="#header-actions">
			<Select
				v-if="tenants.length > 1"
				v-model="region"
				class="w-fit"
				:options="regionOptions"
				:aria-label="__('Mail region')"
			>
				<template #prefix>
					<span
						class="lucide-map-pin size-4 text-ink-gray-5"
						aria-hidden="true"
					/>
				</template>
			</Select>
			<Button
				v-if="canEnable"
				icon-left="lucide-plus"
				:label="__('Add region')"
				@click="enableOpen = true"
			/>
		</Teleport>

		<div
			class="mx-auto flex w-full max-w-5xl flex-col gap-4 px-3 pb-24 pt-3 md:gap-5 md:px-4 md:pt-4 lg:pt-8"
		>
			<template v-if="loading">
				<Skeleton class="h-56 rounded-6" />
				<Skeleton class="h-96 rounded-6" />
			</template>

			<EmptyState
				v-else-if="error && !tenants.length"
				icon="lucide-cloud-off"
				:title="__('Mail couldn\'t load')"
				:description="getErrorMessage(error, __('Try again in a moment.'))"
			>
				<template #action>
					<Button :label="__('Retry')" @click="reload" />
				</template>
			</EmptyState>

			<template v-else-if="tenant">
				<Alert
					v-if="tenant.status === 'Pending'"
					theme="amber"
					:title="__('Mail setup did not finish in {0}', [mailRegionLabel(tenant.mail_region)])"
					:description="
						finishError ||
						(canManageMail
							? __('Nothing was lost. Finish the setup to add domains and accounts.')
							: __('Ask a team admin to finish the setup.'))
					"
					:primary-action="
						canManageMail
							? { label: __('Finish setup'), onClick: finishSetup, loading: finishing }
							: undefined
					"
				/>

				<Alert
					v-else-if="tenant.status === 'Suspended'"
					theme="red"
					:title="__('Mail is suspended in {0}', [mailRegionLabel(tenant.mail_region)])"
					:description="__('The domains in this region do not take mail, and nothing can be changed, until the suspension is lifted. The mail already stored is kept.')"
					:primary-action="
						hasSupport
							? { label: __('Contact support'), onClick: () => openSupport({ Topic: 'Mail' }) }
							: undefined
					"
				/>

				<MailTenantView
					v-else
					:key="tenant.name"
					:tenant="tenant"
					:can-manage="canManageMail"
				/>
			</template>

			<Alert
				v-else-if="unavailable"
				theme="amber"
				:title="__('Mail is under maintenance')"
				:description="__('Mail can\'t be turned on until it is back. Try again in a few minutes.')"
				:primary-action="{ label: __('Retry'), onClick: reload }"
			/>

			<EmptyState
				v-else-if="!regions.length"
				icon="lucide-mail"
				:title="__('Not available yet')"
				:description="__('Mail is not available in any mail region right now. Contact support to check availability.')"
			>
				<template v-if="hasSupport" #action>
					<Button
						:label="__('Contact support')"
						icon-left="lucide-life-buoy"
						@click="openSupport({ Topic: 'Mail' })"
					/>
				</template>
			</EmptyState>

			<EmptyState
				v-else
				icon="lucide-mail"
				:title="__('Set up Mail')"
				:description="
					canManageMail
						? __('Mailboxes on your own domains, for mail clients and for your apps. Turn mail on in a region, add a domain, then create accounts.')
						: __('Mail is not on for this team. Ask a team admin to turn it on or grant you permission to manage mail.')
				"
			>
				<template v-if="canManageMail" #action>
					<Button
						variant="solid"
						:label="__('Enable for team')"
						icon-left="lucide-zap"
						@click="enableOpen = true"
					/>
				</template>
			</EmptyState>
		</div>

		<EnableMailDialog v-model="enableOpen" @enabled="region = $event" />
	</ScrollArea>
</template>
