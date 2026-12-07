<script setup lang="ts">
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { CustomerServer } from '@/types/api'

interface CustomerServersProps {
	servers: CustomerServer[]
	currency: string
}

defineProps<CustomerServersProps>()

function getDetails(server: CustomerServer): string {
	const sites = server.sites.length
		? __('{0} sites', [server.sites.length])
		: __('No sites')
	return [server.plan, server.region, sites].filter(Boolean).join(' · ')
}
</script>

<template>
	<section class="rounded-6 border border-outline-gray-2">
		<h2 class="px-4 pt-4 text-base-medium text-ink-gray-8">
			{{ __('Servers') }}
		</h2>
		<p v-if="!servers.length" class="p-4 text-p-sm text-ink-gray-5">
			{{ __('This customer has no servers yet.') }}
		</p>
		<ul v-else class="mt-2 divide-y divide-outline-gray-1">
			<li
				v-for="server in servers"
				:key="server.name"
				class="flex items-center gap-3 px-4 py-3"
			>
				<div class="min-w-0 flex-1">
					<p class="truncate text-sm-medium text-ink-gray-9">
						{{ server.name }}
					</p>
					<p class="mt-1 truncate text-xs text-ink-gray-5">
						{{ getDetails(server) }}
					</p>
				</div>
				<span class="shrink-0 text-xs text-ink-gray-5"
					>{{ server.status }}</span
				>
				<span
					class="w-24 shrink-0 text-right text-sm tabular-nums text-ink-gray-8"
				>
					{{ __('{0}/mo', [money(server.amount, currency, { trimTrailingZeros: true })]) }}
				</span>
			</li>
		</ul>
	</section>
</template>
