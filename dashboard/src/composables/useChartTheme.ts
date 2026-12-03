import { useChartTokens } from 'frappe-ui/charts'
import { computed, ref } from 'vue'

/** Chart colours that follow the theme. Call it in the setup of the component that draws the chart. */
export const useChartTheme = () => {
	const { tokens } = useChartTokens(ref())

	/** The value of a design token, such as `ink-gray-9`. It is read again when the theme changes. */
	const themeColor = (name: string): string => {
		void tokens.value
		return getComputedStyle(document.documentElement)
			.getPropertyValue(`--${name}`)
			.trim()
	}

	/** A line series whose area fades from `color` to the surface behind the chart. */
	const fadedArea = (
		label: string,
		color: string,
		surface = 'surface-base',
	) => ({
		label,
		color,
		smooth: true,
		echartOptions: {
			// A plain smooth line swings past the values next to a peak.
			smoothMonotone: 'x',
			lineStyle: { width: 1.5 },
			areaStyle: {
				opacity: 0.3,
				color: {
					type: 'linear',
					x: 0,
					y: 0,
					x2: 0,
					y2: 1,
					colorStops: [
						{ offset: 0, color },
						{ offset: 1, color: themeColor(surface) },
					],
				},
			},
		},
	})

	return {
		palette: computed(() => tokens.value.categorical),
		gridLine: computed(() => ({
			lineStyle: { color: themeColor('outline-gray-2') },
		})),
		themeColor,
		fadedArea,
	}
}
