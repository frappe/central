<script setup lang="ts">
import { computed } from 'vue'
import CopyButton from '@/components/common/CopyButton.vue'

interface CodeBlockProps {
	/** Shell commands, one per line. */
	code: string
	/** Shown in the header, such as "bash". */
	language?: string
}

interface Token {
	text: string
	class: string
}

const props = withDefaults(defineProps<CodeBlockProps>(), { language: 'bash' })

// A small shell highlighter: comments, quoted strings, flags, and a leading sudo.
const TOKEN_PATTERN = /(#.*$)|("[^"]*"|'[^']*')|((?<=\s)--?[\w-]+)|(^sudo\b)/g

const lines = computed(() => props.code.split('\n').map(tokenize))

function tokenize(line: string): Token[] {
	const tokens: Token[] = []
	let position = 0
	for (const match of line.matchAll(TOKEN_PATTERN)) {
		const start = match.index ?? 0
		if (start > position)
			tokens.push(...plainTokens(line.slice(position, start)))
		tokens.push({ text: match[0], class: tokenClass(match) })
		position = start + match[0].length
	}
	if (position < line.length) tokens.push(...plainTokens(line.slice(position)))
	return tokens
}

// A wrapped line breaks only at spaces, never at the hyphens in a package name.
function plainTokens(text: string): Token[] {
	return text
		.split(/(\s+)/)
		.filter(Boolean)
		.map((part) => ({
			text: part,
			class: /\s/.test(part) ? '' : 'whitespace-nowrap',
		}))
}

function tokenClass(match: RegExpMatchArray): string {
	if (match[1]) return 'text-ink-gray-5'
	if (match[2]) return 'text-ink-amber-6'
	if (match[3]) return 'whitespace-nowrap text-ink-violet-6'
	return 'text-ink-green-6'
}
</script>

<template>
	<div
		class="overflow-hidden rounded-6 border border-outline-gray-1 bg-surface-gray-1"
	>
		<div
			class="flex items-center justify-between border-b border-outline-gray-1 py-1 pl-3 pr-1"
		>
			<span class="font-mono text-xs text-ink-gray-5">{{ language }}</span>
			<CopyButton size="sm" :text="code" />
		</div>
		<code class="block py-3 pr-4 font-mono text-sm leading-6 text-ink-gray-8">
			<span v-for="(tokens, index) in lines" :key="index" class="flex">
				<span
					class="w-8 shrink-0 select-none pr-3 text-right text-ink-gray-4"
					aria-hidden="true"
					>{{ index + 1 }}</span
				>
				<span class="min-w-0 whitespace-pre-wrap break-words"
					><span
						v-for="(token, tokenIndex) in tokens"
						:key="tokenIndex"
						:class="token.class"
						>{{ token.text }}</span
					></span
				>
			</span>
		</code>
	</div>
</template>
