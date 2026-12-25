export interface PilotCredential {
	name: string
	creation: string
	modified: string
	owner: string
	modified_by: string
	docstatus: 0 | 1 | 2
	parent?: string
	parentfield?: string
	parenttype?: string
	idx?: number
	/**	Pilot Credential ID : Data - Central-minted identity of this pilot→Central credential; Atlas echoes it back on events.	*/
	pilot_credential_id: string
	/**	Team : Link - Team - Owning Central team — the authorization context this credential carries.	*/
	team: string
	/**	Server : Link - Virtual Machine - Soft reference to the hosting VM. Many benches may map to one Virtual Machine; not the identity key. Bound later, once Atlas echoes the VM event.	*/
	server?: string
	/**	Audience ID : Data - The bench's audience id (its VM resource_id), stamped into the `aud` of every token Central mints for it. Set at enrollment; independent of the Virtual Machine link so it survives mirror lag.	*/
	audience_id?: string
	/**	Token Hash : Data - Hash of the bearer token. The plaintext is returned once at mint and never stored.	*/
	token_hash?: string
	/**	Status : Select	*/
	status?: 'Active' | 'Revoked'
	/**	Expires At : Datetime - Optional hard expiry. Empty means no expiry.	*/
	expires_at?: string
	/**	Last Used At : Datetime - Stamped on each successful bench to Central call.	*/
	last_used_at?: string
	/**	Replacement Status : Select - Waiting for Server: the new token is on the server, and Central accepts both tokens until the server first uses the new one. Old Token Ended: only the new token works, and the server has not used it yet. Replaced: the server uses the new token.	*/
	replacement_status?:
		| ''
		| 'Requested'
		| 'Waiting for Server'
		| 'Old Token Ended'
		| 'Replaced'
		| 'Failed'
	/**	Last Replaced At : Datetime - When the old token last stopped working because a new one took its place.	*/
	replaced_at?: string
	/**	Waiting Since : Datetime - When Atlas confirmed the new token that the server has not used yet.	*/
	waiting_since?: string
	/**	Last Attempt At : Datetime - When Central last queued work on this token.	*/
	last_attempt_at?: string
	/**	Operators Alerted At : Datetime - When Central told the operators that this running server does not use its new token.	*/
	operators_alerted_at?: string
	/**	Last Replacement Error : Small Text	*/
	replacement_error?: string
	/**	Pending Token Hash : Data - Hash of the new token, accepted beside the current one until the server uses it.	*/
	pending_token_hash?: string
	/**	Pending Token : Password - The new token, encrypted, so a repeated push sends the same one. Removed when the server uses it.	*/
	pending_token?: string
}
