import { FrappeUI, setConfig, vFocus } from 'frappe-ui'
import { io } from 'socket.io-client'
import { createApp } from 'vue'
import App from '@/App.vue'
import { __ } from '@/lib/translate'
import { router } from '@/router'
import './style.css'

// The new data-fetching composables (useCall/useList) read window.csrf_token —
// injected by central/www/dashboard.py — and POST relative to the served origin,
// so no extra request config is needed beyond the FrappeUI plugin.
const app = createApp(App)
app.use(router)
app.use(FrappeUI)
// The autofocus attribute works once per document, so a page reached in-app uses v-focus.
app.directive('focus', vFocus)
// Templates call __('...') directly; a script imports it from '@/lib/translate'.
app.config.globalProperties.__ = __

if (window.system_timezone) setConfig('systemTimezone', window.system_timezone)

// Flow adds its chat launcher only to Desk and apps-screen pages, so the console loads it here.
if (window.flow_launcher) {
	const script = document.createElement('script')
	script.src = window.flow_launcher.src
	script.defer = true
	script.dataset.island = window.flow_launcher.island
	script.dataset.islandCss = window.flow_launcher.island_css
	document.body.append(script)

	// Capture runs before the chat's handlers, so a console link opens in this tab, not a new one.
	window.addEventListener(
		'click',
		(event) => {
			const path = event.composedPath()
			const link = path.find(
				(node): node is HTMLAnchorElement => node instanceof HTMLAnchorElement,
			)
			const inChat = path.some(
				(node) =>
					node instanceof HTMLElement && node.localName === 'flow-launcher',
			)
			if (!link || !inChat || event.defaultPrevented) return
			if (
				event.button !== 0 ||
				event.metaKey ||
				event.ctrlKey ||
				event.shiftKey
			)
				return

			const url = new URL(link.href)
			if (
				url.origin !== location.origin ||
				!url.pathname.startsWith('/dashboard/')
			)
				return
			event.preventDefault()
			event.stopPropagation()
			void router.push(
				url.pathname.slice('/dashboard'.length) + url.search + url.hash,
			)
		},
		true,
	)
}
if (window.max_file_size) setConfig('maxFileSize', window.max_file_size)

// Where Socket.IO listens: what Frappe put on the page when it served it, else the
// bench's own `socketio_port`, compiled in by vite.config.ts. Never a guess — a wrong
// port looks exactly like a working app whose live updates silently never arrive.
const socketioPort = window.socketio_port ?? __SOCKETIO_PORT__
if (!socketioPort)
	console.warn(
		'No Socket.IO port in the page boot or the bench config. Live updates are off.',
	)

const host = window.location.hostname
const siteName = import.meta.env.DEV ? host : window.site_name
const port = window.location.port ? `:${socketioPort}` : ''
const protocol = port ? 'http' : 'https'
app.config.globalProperties.$socket = io(
	`${protocol}://${host}${port}/${siteName}`,
	{ withCredentials: true },
)

if (window.lang) document.documentElement.lang = window.lang

router.isReady().then(() => app.mount('#app'))
