<script setup lang="ts">
import { Badge } from 'frappe-ui'
import { computed, ref, useId } from 'vue'
import DnsRecordsTable from '@/components/common/DnsRecordsTable.vue'
import { __ } from '@/lib/translate'
import type { MailDnsRecord, MailDnsRecordGroup } from '@/types/mail'

interface Props {
	group: MailDnsRecordGroup
	records: MailDnsRecord[]
	/** Whether the records show before the person opens the group. */
	startOpen: boolean
}

const props = defineProps<Props>()

const open = ref(props.startOpen)
const bodyId = useId()

// Shown on the header, so a closed group still says what was found.
const found = computed(
	() => props.records.filter((record) => record.is_verified).length,
)
</script>

<template>
	<section class="overflow-hidden rounded-6 border border-outline-gray-2">
		<h3>
			<button
				type="button"
				class="flex w-full items-center gap-2 px-4 py-3 text-left hover:bg-surface-gray-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-outline-gray-3"
				:aria-expanded="open"
				:aria-controls="bodyId"
				@click="open = !open"
			>
				<span class="text-sm-medium text-ink-gray-8">{{ group.label }}</span>
				<Badge
					:theme="group.is_mandatory ? 'blue' : 'gray'"
					:label="group.is_mandatory ? __('Required') : __('Optional')"
				/>
				<span class="ml-auto text-sm text-ink-gray-5">
					{{ __('{0} of {1} found', [found, records.length]) }}
				</span>
				<span
					class="lucide-chevron-down size-4 shrink-0 text-ink-gray-5 transition-transform duration-150 ease-out"
					:class="{ 'rotate-180': open }"
					aria-hidden="true"
				/>
			</button>
		</h3>

		<div
			v-show="open"
			:id="bodyId"
			class="space-y-3 border-t border-outline-gray-1 px-4 py-3"
		>
			<p v-if="group.description" class="text-p-sm text-ink-gray-6">
				{{ group.description }}
			</p>
			<DnsRecordsTable :records="records" :caption="group.label" />
		</div>
	</section>
</template>
