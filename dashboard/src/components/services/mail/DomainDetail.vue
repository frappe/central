<script setup lang="ts">
import { Alert, Badge, Button, Skeleton } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import DnsRecordsTable from '@/components/common/DnsRecordsTable.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import DomainSettings from '@/components/services/mail/DomainSettings.vue'
import MailDetailHeader from '@/components/services/mail/MailDetailHeader.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'
import { mailRegionLabel } from '@/composables/useMail'
import { useMailDomain } from '@/composables/useMailDomains'
import { timeAgo } from '@/lib/datetime'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailTenant } from '@/types/mail'

interface Props {
	tenant: MailTenant
	/** The domain name. The parent keys this component by it. */
	name: string
	canManage: boolean
}

const props = defineProps<Props>()

const router = useRouter()
const mailRoute = { path: '/mail', query: { region: props.tenant.mail_region } }
useBreadcrumbs().setBreadcrumbs([
	{ label: __('Mail'), route: mailRoute },
	{ label: props.name },
])

const {
	domain,
	loading,
	error,
	reload,
	isVerified,
	recordGroups,
	records,
	verifyDomain,
	updateDomain,
	deleteDomain,
} = useMailDomain(props.tenant.name, props.name)

const facts = computed(() => [
	{ icon: 'lucide-map-pin', label: mailRegionLabel(props.tenant.mail_region) },
	...(domain.value
		? [
				{
					icon: 'lucide-calendar-days',
					label: __('Added {0}', [timeAgo(domain.value.created_at)]),
				},
			]
		: []),
])

const status = computed(() => {
	if (!domain.value?.enabled)
		return { theme: 'gray' as const, label: __('Disabled') }
	return isVerified.value
		? { theme: 'green' as const, label: __('Active') }
		: { theme: 'amber' as const, label: __('Waiting for DNS') }
})

const groups = computed(() =>
	recordGroups.value
		.map((group) => ({
			...group,
			records: records.value.filter((record) => record.group === group.key),
		}))
		.filter((group) => group.records.length),
)

const checking = ref(false)
const checkError = ref('')
const checkNote = ref('')

const check = async (): Promise<void> => {
	checking.value = true
	checkError.value = ''
	checkNote.value = ''
	try {
		const result = await verifyDomain()
		if (result.inconclusive)
			checkNote.value = __(
				'{0} records could not be checked. They keep their last state. Try again in a few minutes.',
				[result.inconclusive],
			)
		else if (!result.is_verified)
			checkNote.value = __(
				'Some required records were not found. A new record can take a few minutes to appear.',
			)
	} catch (e) {
		checkError.value = getErrorMessage(e, __('Try again in a moment.'))
	} finally {
		checking.value = false
	}
}

const checkErrorTitle = __("Couldn't check the DNS records")
</script>

<template>
	<div v-if="loading" class="space-y-3" aria-busy="true">
		<Skeleton class="h-20 rounded-6" />
		<Skeleton class="h-64 rounded-6" />
	</div>

	<EmptyState
		v-else-if="!domain"
		icon="lucide-globe"
		:title="__('Domain couldn\'t load')"
		:description="getErrorMessage(error, __('It may have been deleted, or it belongs to another team.'))"
	>
		<template #action>
			<div class="flex gap-2">
				<Button :label="__('Back to Mail')" :route="mailRoute" />
				<Button :label="__('Retry')" @click="reload" />
			</div>
		</template>
	</EmptyState>

	<template v-else>
		<MailDetailHeader icon="lucide-globe" :title="domain.domain" :facts="facts">
			<Badge size="lg" :theme="status.theme" :label="status.label" />
		</MailDetailHeader>

		<Alert
			v-if="domain.enabled && !isVerified"
			theme="amber"
			:title="__('This domain does not take mail yet')"
			:description="__('Publish the required records below at your DNS provider. The records are checked every hour, and you can check them now.')"
		/>

		<div class="divide-y divide-outline-gray-1">
			<SettingsSection
				:title="__('DNS records')"
				:help="__('Records to publish at your DNS provider')"
				:description="__('The required records let other mail servers trust mail from this domain. The others receive mail and report on its delivery.')"
			>
				<template v-if="canManage && domain.enabled" #actions>
					<Button
						icon-left="lucide-refresh-cw"
						:label="__('Check now')"
						:loading="checking"
						@click="check"
					/>
				</template>

				<Alert
					v-if="checkError"
					theme="red"
					:title="checkErrorTitle"
					:description="checkError"
				/>
				<p
					v-else-if="checkNote"
					class="text-p-sm text-ink-gray-7"
					role="status"
				>
					{{ checkNote }}
				</p>

				<section v-for="group in groups" :key="group.key" class="space-y-3">
					<div class="space-y-1">
						<h3 class="flex items-center gap-2 text-sm-medium text-ink-gray-8">
							{{ group.label }}
							<Badge
								:theme="group.is_mandatory ? 'blue' : 'gray'"
								:label="group.is_mandatory ? __('Required') : __('Optional')"
							/>
						</h3>
						<p v-if="group.description" class="text-p-sm text-ink-gray-6">
							{{ group.description }}
						</p>
					</div>

					<DnsRecordsTable :records="group.records" :caption="group.label" />
				</section>
			</SettingsSection>

			<DomainSettings
				:domain="domain"
				:can-manage="canManage"
				:update="updateDomain"
				:remove="deleteDomain"
				@deleted="router.push(mailRoute)"
			/>
		</div>
	</template>
</template>
