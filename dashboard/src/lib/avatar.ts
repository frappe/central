type AvatarTheme = 'gray' | 'blue' | 'green' | 'amber' | 'red' | 'violet'

const THEMES: AvatarTheme[] = ['blue', 'green', 'amber', 'violet', 'red']

/** A fixed colour per person, so one person looks the same in every list. */
export const getAvatarTheme = (
	user: string | null | undefined,
): AvatarTheme => {
	if (!user) return 'gray'

	const sum = [...user].reduce(
		(total, letter) => total + letter.charCodeAt(0),
		0,
	)

	return THEMES[sum % THEMES.length]
}
