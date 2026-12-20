import { useChartTokens } from 'frappe-ui/charts'
import { ref } from 'vue'

export const useThemeColor = () => {
	const { tokens } = useChartTokens(ref())

	return (name: string): string => {
		void tokens.value

		return getComputedStyle(document.documentElement)
			.getPropertyValue(`--${name}`)
			.trim()
	}
}
