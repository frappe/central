<script setup lang="ts">
import { Button, Dialog, TabButtons } from 'frappe-ui'
import { computed, ref } from 'vue'
import CodeBlock from '@/components/common/CodeBlock.vue'
import CopyableValue from '@/components/common/CopyableValue.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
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
	{ label: __('AI agent'), value: 'agent' },
]
// How a request reaches the app. `via` is how it gets to this stop.
const route = [
	{ stop: __('Frappe Cloud proxy'), via: 'HTTPS' },
	{ stop: __('Web server'), via: 'HTTP :80' },
	{ stop: __('Your app'), via: ':3000' },
]
const codeClass = 'rounded-4 bg-surface-gray-2 px-1 font-mono text-ink-gray-9'
const stopClass =
	'rounded-5 border border-outline-gray-2 bg-surface-white px-1.5 py-0.5'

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
		"        proxy_pass http://127.0.0.1:3000;  # your app's port",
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
		"    reverse_proxy 127.0.0.1:3000  # your app's port",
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
	<SettingsSection
		:title="__('Public domain')"
		:description="__('A free HTTPS address for this server.')"
	>
		<template #actions>
			<div class="flex shrink-0 items-center gap-2">
				<Button :label="__('Serve an app')" @click="isSetupOpen = true" />
				<Button
					variant="ghost"
					icon="lucide-arrow-up-right"
					:label="__('Open {0}', [domain])"
					:tooltip="__('Shows an error until an app runs on port 80')"
					:href="`https://${domain}`"
				/>
			</div>
		</template>

		<CopyableValue :value="domain" :label="__('Public domain')" />

		<Dialog
			v-model:open="isSetupOpen"
			:title="__('Serve your app on this domain')"
			size="2xl"
		>
			<div class="space-y-4">
				<ol
					class="flex flex-col items-start gap-1.5 overflow-x-auto whitespace-nowrap rounded-6 sm:flex-row sm:items-center bg-surface-gray-1 p-2.5 text-p-sm text-ink-gray-8"
					:aria-label="__('How a request reaches your app')"
				>
					<li :class="[stopClass, 'shrink-0']">{{ __('Visitor') }}</li>
					<li
						v-for="hop in route"
						:key="hop.stop"
						class="flex shrink-0 items-center gap-1.5"
					>
						<code :class="codeClass">{{ hop.via }}</code>
						<span
							class="lucide-arrow-right size-3.5 text-ink-gray-5"
							aria-hidden="true"
						/>
						<span :class="stopClass">{{ hop.stop }}</span>
					</li>
				</ol>
				<p class="text-p-sm text-ink-gray-7">
					{{ __('Do not redirect to HTTPS on this server. The proxy already serves HTTPS, so a redirect loops.') }}
				</p>
				<TabButtons
					v-model="setup"
					:options="setups"
					:aria-label="__('Setup examples')"
				/>
				<CopyableValue
					v-if="setup === 'agent'"
					:value="examples.agent"
					:label="__('AI agent')"
					block
					class="whitespace-pre-wrap text-p-sm"
				/>
				<CodeBlock v-else :code="examples[setup]" />
			</div>
		</Dialog>
	</SettingsSection>
</template>
