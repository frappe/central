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
const tableId = useId()

// Shown on the header, so a closed group still says what was found.
const found = computed(
	() => props.records.filter((record) => record.is_verified).length,
)
</script>

<template>
	<section class="space-y-3">
		<div class="space-y-1">
			<h3>
				<button
					type="button"
					class="flex w-full items-center gap-2 rounded-4 text-left text-sm-medium text-ink-gray-8 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
					:aria-expanded="open"
					:aria-controls="tableId"
					@click="open = !open"
				>
					<span
						class="lucide-chevron-right size-4 shrink-0 text-ink-gray-5 transition-transform duration-150 ease-out"
						:class="{ 'rotate-90': open }"
						aria-hidden="true"
					/>
					{{ group.label }}
					<Badge
						:theme="group.is_mandatory ? 'blue' : 'gray'"
						:label="group.is_mandatory ? __('Required') : __('Optional')"
					/>
					<span class="ml-auto text-sm font-normal text-ink-gray-5">
						{{ __('{0} of {1} found', [found, records.length]) }}
					</span>
				</button>
			</h3>
			<p v-if="group.description" class="pl-6 text-p-sm text-ink-gray-6">
				{{ group.description }}
			</p>
		</div>

		<DnsRecordsTable
			v-show="open"
			:id="tableId"
			:records="records"
			:caption="group.label"
		/>
	</section>
</template>
