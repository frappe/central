<script setup lang="ts">
import { Badge } from 'frappe-ui'
import CopyableValue from '@/components/common/CopyableValue.vue'
import { __ } from '@/lib/translate'

export interface DnsRecord {
	type: string
	/** The name to enter at the DNS provider, such as `@` or `_dmarc`. */
	host: string
	value: string
	/** Read for an MX and an SRV record. */
	priority?: number | null
	/** Read for an SRV record. */
	weight?: number | null
	port?: number | null
	/** Leave out when the record has no state to show. */
	is_verified?: boolean
}

interface Props {
	records: DnsRecord[]
	/** Names the table for a screen reader, such as "Email authentication records". */
	caption: string
}

defineProps<Props>()

/** The numbers a provider asks for beside the value. Other record types have none. */
const details = (record: DnsRecord): string => {
	if (record.type === 'MX') return __('Priority {0}', [record.priority ?? 0])
	if (record.type === 'SRV')
		return __('Priority {0}, weight {1}, port {2}', [
			record.priority ?? 0,
			record.weight ?? 0,
			record.port ?? 0,
		])
	return ''
}
</script>

<template>
	<div class="overflow-x-auto">
		<table class="w-full border-separate border-spacing-0 text-left">
			<caption class="sr-only">
				{{ caption }}
			</caption>
			<thead>
				<tr class="text-sm text-ink-gray-5">
					<th scope="col" class="w-16 pb-2 pr-3 font-normal">
						{{ __('Type') }}
					</th>
					<th scope="col" class="w-1/4 pb-2 pr-3 font-normal">
						{{ __('Name') }}
					</th>
					<th scope="col" class="pb-2 pr-3 font-normal">{{ __('Value') }}</th>
					<th
						v-if="records.some((record) => record.is_verified !== undefined)"
						scope="col"
						class="w-24 pb-2 font-normal"
					>
						{{ __('Status') }}
					</th>
				</tr>
			</thead>

			<tbody>
				<tr
					v-for="record in records"
					:key="`${record.type} ${record.host} ${record.value}`"
					class="align-top"
				>
					<td
						class="border-t border-outline-gray-1 py-2.5 pr-3 text-sm-medium text-ink-gray-8"
					>
						{{ record.type }}
					</td>
					<td class="border-t border-outline-gray-1 py-2.5 pr-3">
						<CopyableValue :value="record.host" :label="__('Name')" />
					</td>
					<td class="border-t border-outline-gray-1 py-2.5 pr-3">
						<CopyableValue
							class="line-clamp-3"
							:value="record.value"
							:label="__('Value')"
						/>
						<p v-if="details(record)" class="text-xs text-ink-gray-5">
							{{ details(record) }}
						</p>
					</td>
					<td
						v-if="record.is_verified !== undefined"
						class="border-t border-outline-gray-1 py-2.5"
					>
						<Badge
							:theme="record.is_verified ? 'green' : 'amber'"
							:label="record.is_verified ? __('Found') : __('Not found')"
						/>
					</td>
				</tr>
			</tbody>
		</table>
	</div>
</template>
