import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from '@playwright/test'
import sharp from 'sharp'

const directory = path.dirname(fileURLToPath(import.meta.url))
const MEDIA = path.resolve(directory, '../content/media')
// The frame that run.mjs adds around a shot, in image pixels at density 2.
const FRAME_PADDING = 56
// The console sidebar width in image pixels, cut from a window that sits on top of another.
const SIDEBAR_WIDTH = 482

const LAYERS = [
	{ name: 'get-started/console', style: 'left:48px;top:48px;width:1080px' },
	{ name: 'get-started/server-running', cropSidebar: true, style: 'left:660px;top:220px;width:892px' },
	{ name: 'billing/spend', style: 'left:150px;top:520px;width:380px' },
]

const THEMES = {
	light: {
		background: 'linear-gradient(135deg, #F8F8F8, #E3E8EF)',
		glow: 'rgba(255, 255, 255, 0.9)',
		shadow: '0 30px 60px -20px rgba(15, 23, 42, 0.35), 0 0 0 1px rgba(0, 0, 0, 0.08)',
	},
	dark: {
		background: 'linear-gradient(135deg, #1F1F1F, #0E0E0E)',
		glow: 'rgba(60, 60, 60, 0.6)',
		shadow: '0 30px 60px -20px rgba(0, 0, 0, 0.8), 0 0 0 1px rgba(255, 255, 255, 0.10)',
	},
}

/**
 * Builds media/<theme>/get-started/overview.webp from shots that run.mjs captured.
 * Run it after `node capture/run.mjs get-started/` and `node capture/run.mjs billing/spend`.
 */
async function main() {
	const browser = await chromium.launch()
	for (const [theme, colors] of Object.entries(THEMES)) {
		const page = await browser.newPage({ viewport: { width: 1600, height: 960 }, deviceScaleFactor: 2 })
		await page.setContent(await getHtml(theme, colors), { waitUntil: 'load' })
		const image = await page.screenshot()
		await sharp(image).webp({ quality: 90 }).toFile(path.join(MEDIA, theme, 'get-started/overview.webp'))
		await page.close()
		console.log(`${theme} get-started/overview`)
	}
	await browser.close()
}

async function getHtml(theme, colors) {
	const images = await Promise.all(
		LAYERS.map(async (layer) => {
			const source = await getWindow(theme, layer)
			return `<img src="${source}" style="position:absolute;${layer.style};border-radius:12px;box-shadow:${colors.shadow}">`
		}),
	)
	return `<body style="margin:0">
		<div style="position:relative;width:1600px;height:960px;overflow:hidden;background:${colors.background}">
			<div style="position:absolute;inset:0;background:radial-gradient(circle at 15% 0%, ${colors.glow}, transparent 60%)"></div>
			${images.join('\n')}
		</div>
	</body>`
}

/** The window inside a framed shot, as a data URL. */
async function getWindow(theme, { name, cropSidebar }) {
	const file = path.join(MEDIA, theme, `${name}.webp`)
	const { width, height } = await sharp(file).metadata()
	const left = cropSidebar ? SIDEBAR_WIDTH : 0
	const window = await sharp(file)
		.extract({
			left: FRAME_PADDING + left,
			top: FRAME_PADDING,
			width: width - FRAME_PADDING * 2 - left,
			height: height - FRAME_PADDING * 2,
		})
		.png()
		.toBuffer()
	return `data:image/png;base64,${window.toString('base64')}`
}

await main()
