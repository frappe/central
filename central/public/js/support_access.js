const form = document.getElementById('answer')

form?.addEventListener('submit', async (event) => {
	event.preventDefault()
	const buttons = form.querySelectorAll('button')
	buttons.forEach((button) => (button.disabled = true))

	const response = await fetch('/api/method/central.api.support.answer_site_access', {
		method: 'POST',
		headers: {
			'Content-Type': 'application/json',
			'X-Frappe-CSRF-Token': form.dataset.csrfToken,
		},
		body: JSON.stringify({
			access: form.dataset.access,
			email: form.dataset.email,
			signature: form.dataset.signature,
			answer: event.submitter.value,
		}),
	}).catch(() => null)

	if (response?.ok) {
		window.location.reload()
		return
	}
	const error = document.getElementById('error')
	error.textContent = (await getServerMessage(response)) || form.dataset.error
	error.hidden = false
	buttons.forEach((button) => (button.disabled = false))
})

/** The first message Frappe sent with a refused answer, such as "already answered". */
async function getServerMessage(response) {
	const body = await response?.json().catch(() => null)
	const messages = JSON.parse(body?._server_messages || '[]')
	return messages.length ? JSON.parse(messages[0]).message : null
}
