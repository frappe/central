<template>
	<span class="border-spinner" aria-hidden="true" />
</template>

<style scoped>
/* An arc that runs over a faint track along the parent's border, as Pilot's status ring does.
   Put it inside a `relative` tile and set the color with a text color class. */
@property --border-spinner-angle {
	syntax: "<angle>";
	inherits: false;
	initial-value: 0deg;
}

.border-spinner {
	position: absolute;
	inset: -1px;
	padding: 1.5px;
	border-radius: inherit;
	pointer-events: none;
	background: conic-gradient(
		from var(--border-spinner-angle),
		currentColor 0deg 90deg,
		color-mix(in srgb, currentColor 15%, transparent) 90deg 360deg
	);
	-webkit-mask:
		linear-gradient(#000 0 0) content-box,
		linear-gradient(#000 0 0);
	-webkit-mask-composite: xor;
	mask-composite: exclude;
	animation: border-spinner 1.1s linear infinite;
}

@keyframes border-spinner {
	to {
		--border-spinner-angle: 360deg;
	}
}

@media (prefers-reduced-motion: reduce) {
	.border-spinner {
		animation: none;
	}
}
</style>
