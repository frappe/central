import { call } from 'frappe-ui'
import { ref } from 'vue'
import type { VirtualMachineRow } from '@/composables/useServers'
import { getSentenceParts } from '@/lib/activity'
import { formatDateTime } from '@/lib/datetime'
import { reportError } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { ActivityEvent } from '@/types/activity'

const COMPASS_AGENT = 'central/Compass'

/** Starts a Compass chat on a fixed question and opens it in the side panel. */
export function useAskCompass() {
	const asking = ref(false)
	const canAsk = Boolean(window.flow_launcher)

	async function ask(title: string, question: string): Promise<void> {
		if (asking.value) return
		asking.value = true
		try {
			const session = await call<{ name: string }>(
				'frappe.flow.api.create_session',
				{ agent: COMPASS_AGENT, title },
			)
			await call('frappe.flow.api.run', {
				session: session.name,
				message: question,
			})
			window.flow?.open({ session: session.name })
		} catch (error) {
			reportError(error, { title: __("Couldn't ask Compass") })
		} finally {
			asking.value = false
		}
	}

	function askAboutServer(server: VirtualMachineRow): Promise<void> {
		const name = server.title || server.resource_id
		return ask(
			__('About {0}', [name]),
			__(
				'Check my server {0} ({1}): its state, usage, recent activity and anything that needs attention. Do not make changes.',
				[name, server.resource_id],
			),
		)
	}

	function askAboutFailure(event: ActivityEvent): Promise<void> {
		const { resource, occurred_at: time, error, status } = event
		const sentence = getSentenceParts(event)
			.map((part) => (part.role === 'resource' ? resource.label : part.text))
			.join('')
		return ask(
			__('Why {0} failed', [resource.label]),
			__(
				'Why did this fail, and what should I do next? Event: "{0}" on {1} ({2}) at {3}. Result: "{4}" Do not make changes.',
				[
					sentence,
					resource.label,
					resource.name,
					formatDateTime(time),
					error || status,
				],
			),
		)
	}

	return { canAsk, asking, askAboutServer, askAboutFailure }
}
