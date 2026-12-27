<script setup lang="ts">
import { Button, ScrollArea, Skeleton } from 'frappe-ui'
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import EmptyState from '@/components/common/EmptyState.vue'
import { useMail } from '@/composables/useMail'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailTenant } from '@/types/mail'

// The frame of a page under /mail/:region. Its slot renders only once the region has
// an active Mail Tenant, so the page inside can load what that tenant holds.
defineSlots<{ default: (props: { tenant: MailTenant }) => unknown }>()

const route = useRoute()
const { tenants, loading, error, reload, tenantIn } = useMail()

const tenant = computed(() => tenantIn(String(route.params.region)))
</script>

<template>
	<ScrollArea class="h-full">
		<div
			class="mx-auto flex w-full max-w-4xl flex-col gap-4 px-3 pb-24 pt-3 md:px-4 md:pt-4 lg:pt-8"
		>
			<div v-if="loading" class="space-y-3" aria-busy="true">
				<Skeleton class="h-20 rounded-6" />
				<Skeleton class="h-64 rounded-6" />
			</div>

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

			<EmptyState
				v-else-if="tenant?.status !== 'Active'"
				icon="lucide-mail"
				:title="__('Mail is not ready in this region')"
				:description="__('Mail may be off or suspended here, or it belongs to another team.')"
			>
				<template #action>
					<Button :label="__('Back to Mail')" route="/mail" />
				</template>
			</EmptyState>

			<slot v-else :tenant="tenant" />
		</div>
	</ScrollArea>
</template>
