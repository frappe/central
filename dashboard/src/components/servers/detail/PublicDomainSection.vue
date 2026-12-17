<script setup lang="ts">
import { Button, Dialog } from 'frappe-ui'
import { computed, ref } from 'vue'
import CodeBlock from '@/components/common/CodeBlock.vue'
import CopyableValue from '@/components/common/CopyableValue.vue'
import { __ } from '@/lib/translate'

interface Props {
	domain: string
}

const props = defineProps<Props>()
const isSetupOpen = ref(false)

// The proxy ends TLS and connects to the private IPv6 address, so the server must
// listen on IPv6 and must not redirect plain HTTP to HTTPS.
const steps = computed(() =>
	[
		'sudo apt-get install -y nginx',
		"sudo tee /etc/nginx/sites-available/default > /dev/null <<'EOF'",
		'server {',
		'    listen [::]:80 default_server;',
		`    server_name ${props.domain};`,
		'    location / {',
		'        proxy_pass http://127.0.0.1:3000;  # your app',
		'        proxy_set_header Host $host;',
		'        proxy_set_header X-Forwarded-Proto $http_x_forwarded_proto;',
		'    }',
		'}',
		'EOF',
		'sudo systemctl reload nginx',
	].join('\n'),
)
</script>

<template>
	<section class="flex items-center gap-3 py-4 first:pt-0">
		<h2 class="w-32 shrink-0 text-base-semibold text-ink-gray-8">
			{{ __('Public domain') }}
		</h2>

		<div class="min-w-0 flex-1 truncate">
			<CopyableValue :value="domain" :label="__('Public domain')" />
		</div>

		<Button :label="__('Set up')" @click="isSetupOpen = true" />
		<Button
			variant="ghost"
			icon="lucide-arrow-up-right"
			:label="__('Open {0}', [domain])"
			:tooltip="__('Open')"
			:href="`https://${domain}`"
		/>

		<Dialog
			v-model:open="isSetupOpen"
			:title="__('Serve your app on {0}', [domain])"
			size="2xl"
		>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">
					{{ __(
							'The regional proxy serves HTTPS on this domain and sends plain HTTP to port 80 on this server over IPv6. Do not redirect to HTTPS on the server. Keep the Frappe Cloud network rule in the firewall.',
						) }}
				</p>
				<CodeBlock :code="steps" />
			</div>
		</Dialog>
	</section>
</template>
