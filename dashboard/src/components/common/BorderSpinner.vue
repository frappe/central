<template>
	<span class="border-spinner" aria-hidden="true" />
</template>

<style scoped>
/* A short arc that runs along the parent's border, corners included. Put it inside a `relative` tile
   and set the arc color with a text color class. */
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
		currentColor 0 18%,
		transparent 18%
	);
	-webkit-mask:
		linear-gradient(#000 0 0) content-box,
		linear-gradient(#000 0 0);
	-webkit-mask-composite: xor;
	mask-composite: exclude;
	animation: border-spinner 1.4s linear infinite;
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
