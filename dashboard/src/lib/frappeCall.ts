// Throws the call's error, so one try/catch covers the toast and the busy cleanup.
export async function submitOrThrow<TParams extends object>(
	call: { submit: (params: TParams) => Promise<unknown>; error: unknown },
	params: TParams,
): Promise<void> {
	await call.submit(params)
	if (call.error) throw call.error
}
