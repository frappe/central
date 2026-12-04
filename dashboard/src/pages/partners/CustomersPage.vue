<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import CopyableValue from '@/components/common/CopyableValue.vue'
import CustomerListView from '@/components/partners/CustomerListView.vue'
import EndPartnerLinkDialog from '@/components/partners/EndPartnerLinkDialog.vue'
import PayerChangeDialog, {
	type PayerChange,
} from '@/components/partners/PayerChangeDialog.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import {
	getPartnerPayerChange,
	type PartnerPayerAction,
	useTeamCustomers,
} from '@/composables/usePartnerLinks'
import { useSession } from '@/composables/useSession'
import type { CustomerLink, PartnerLink } from '@/types/api'

const session = useSession()
const router = useRouter()
const { canManagePartners, canViewBilling } = useCapabilities()
const { customers, loading, error, reload } = useTeamCustomers()

const ending = ref<PartnerLink | null>(null)
const payerChange = ref<PayerChange | null>(null)
const rows = computed(() => customers.value?.customers ?? [])
const partnerCode = computed(() => customers.value?.partner_code ?? '')
const currency = computed(() => customers.value?.currency ?? '')

function openTeam(row: CustomerLink): void {
	session.setActiveTeam(row.customer_team, '/dashboard/servers')
}

function openCustomer(row: CustomerLink): void {
	router.push({ name: 'Customer', params: { link: row.name } })
}

function changePayer(row: CustomerLink, action: PartnerPayerAction): void {
	payerChange.value = getPartnerPayerChange(row, action, currency.value)
}
</script>

<template>
	<div class="flex h-full flex-col">
		<Teleport defer to="#header-actions">
			<span v-if="partnerCode" class="flex items-center gap-2">
				<span class="text-sm text-ink-gray-5">{{ __('Partner code') }}</span>
				<CopyableValue :value="partnerCode" :label="__('Partner code')" />
			</span>
			<Button
				:label="__('Refresh')"
				icon-left="lucide-refresh-cw"
				:loading="loading"
				@click="reload"
			/>
		</Teleport>

		<div class="flex min-h-0 w-full flex-1 flex-col p-3 md:p-4">
			<CustomerListView
				:rows="rows"
				:loading="loading"
				:error="error"
				:can-manage="canManagePartners"
				:can-view-billing="canViewBilling"
				@open="openTeam"
				@row-click="openCustomer"
				@view-bill="router.push('/billing')"
				@accept="changePayer($event, 'accept')"
				@decline="changePayer($event, 'decline')"
				@stop-paying="changePayer($event, 'stop')"
				@end="ending = $event"
				@retry="reload"
			/>
		</div>

		<PayerChangeDialog v-model:target="payerChange" @changed="reload" />
		<EndPartnerLinkDialog
			v-model:target="ending"
			:other-team-name="ending?.customer_name ?? ''"
			@ended="reload"
		/>
	</div>
</template>
