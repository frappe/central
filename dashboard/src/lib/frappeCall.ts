// frappe-ui's useCall submit() already rejects with the server's error. The
// helper stays for the mutation composables that call it, where a single
// try/catch covers both the toast and the `busy` cleanup.
export async function submitOrThrow<TParams extends object>(
	call: { submit: (params: TParams) => Promise<unknown>; error: unknown },
	params: TParams,
): Promise<void> {
	await call.submit(params)
	if (call.error) throw call.error
}
