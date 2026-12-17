<script setup lang="ts">
import { Button, Dialog, TabButtons } from 'frappe-ui'
import { computed, ref } from 'vue'
import CodeBlock from '@/components/common/CodeBlock.vue'
import CopyableValue from '@/components/common/CopyableValue.vue'
import { __ } from '@/lib/translate'

interface Props {
	domain: string
}

type Setup = 'nginx' | 'caddy' | 'traefik' | 'agent'

const props = defineProps<Props>()
const isSetupOpen = ref(false)
const setup = ref<Setup>('nginx')
const setups = [
	{ label: __('nginx'), value: 'nginx' },
	{ label: __('Caddy'), value: 'caddy' },
	{ label: __('Traefik'), value: 'traefik' },
	{ label: __('Agent prompt'), value: 'agent' },
]

// The proxy ends TLS and connects from the Frappe Cloud network (fdaa::/16) to the
// private IPv6 address. Each example listens on IPv6 port 80, gets no certificate, and
// keeps the X-Forwarded-Proto header that the proxy sets.
const examples = computed<Record<Setup, string>>(() => ({
	nginx: [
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
	caddy: [
		'sudo apt-get install -y caddy',
		"sudo tee /etc/caddy/Caddyfile > /dev/null <<'EOF'",
		'{',
		'    servers {',
		'        trusted_proxies static fdaa::/16',
		'    }',
		'}',
		`http://${props.domain} {`,
		'    reverse_proxy 127.0.0.1:3000  # your app',
		'}',
		'EOF',
		'sudo systemctl reload caddy',
	].join('\n'),
	traefik: [
		'docker network create web',
		'docker run -d --name traefik --restart unless-stopped --network web -p 80:80 \\',
		'  -v /var/run/docker.sock:/var/run/docker.sock:ro traefik:v3.3 \\',
		'  --providers.docker.exposedbydefault=false \\',
		'  --entrypoints.web.address=:80 \\',
		'  --entrypoints.web.forwardedheaders.trustedips=fdaa::/16',
		'docker run -d --name app --restart unless-stopped --network web \\',
		'  -l traefik.enable=true \\',
		`  -l 'traefik.http.routers.app.rule=Host(\`${props.domain}\`)' \\`,
		'  -l traefik.http.services.app.loadbalancer.server.port=3000 \\',
		'  your-app-image',
	].join('\n'),
	agent: [
		`Set up this Ubuntu server to serve my web app at https://${props.domain}.`,
		'The Frappe Cloud proxy ends TLS and sends plain HTTP to port 80 of this server over IPv6, from fdaa::/16.',
		`Run a reverse proxy on port 80 (IPv6 and IPv4) for ${props.domain} that forwards to my app. Ask me which port the app uses.`,
		'Do not get a certificate and do not redirect HTTP to HTTPS. Trust X-Forwarded-Proto and X-Forwarded-For from fdaa::/16.',
		`Check the result with: curl -I https://${props.domain}`,
	].join('\n'),
}))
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
				<TabButtons v-model="setup" :options="setups" />
				<CopyableValue
					v-if="setup === 'agent'"
					:value="examples.agent"
					:label="__('Agent prompt')"
					block
					class="whitespace-pre-wrap text-p-sm"
				/>
				<CodeBlock v-else :code="examples[setup]" />
			</div>
		</Dialog>
	</section>
</template>
