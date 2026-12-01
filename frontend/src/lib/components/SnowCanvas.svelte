<script lang="ts">
	import { theme } from '$lib/stores/theme.svelte';
	import { snow } from '$lib/stores/snow.svelte';

	// Brief: ≤55 flakes, 60 FPS, DPR-aware, pause on prefers-reduced-motion
	// and hidden tabs, destroy on unmount, fixed BEHIND the content.
	const MAX_FLAKES = 55;
	const MIN_R = 0.8;
	const MAX_R = 3.2;
	const BASE_SPEED = 14; // px/s for the smallest flake; scales with size
	const WIND = 8; // px/s of global horizontal drift

	interface Flake {
		x: number;
		y: number;
		r: number;
		vy: number;
		driftAmp: number;
		driftPhase: number;
		driftSpeed: number;
		alpha: number;
	}

	let canvas = $state<HTMLCanvasElement | undefined>();

	let ctx: CanvasRenderingContext2D | null = null;
	let flakes: Flake[] = [];
	// Set from the --snow-rgb design token (app.css) before the first frame;
	// empty means "token unreadable" and drawing is skipped.
	let flakeColor = '';
	let rafId = 0;
	let lastTs = 0;

	function flakeCount(width: number): number {
		// Lighter on phones, capped at 55 everywhere (brief).
		return Math.min(MAX_FLAKES, Math.round(width / 22) + 18);
	}

	function spawnFlake(width: number, height: number, fromTop: boolean): Flake {
		const r = MIN_R + Math.random() * (MAX_R - MIN_R);
		return {
			x: Math.random() * width,
			y: fromTop ? -MAX_R : Math.random() * height,
			r,
			vy: BASE_SPEED * (0.6 + (r / MAX_R) * 1.6),
			driftAmp: 12 + Math.random() * 26,
			driftPhase: Math.random() * Math.PI * 2,
			driftSpeed: 0.4 + Math.random() * 0.8,
			alpha: 0.35 + Math.random() * 0.5
		};
	}

	function resize(): void {
		if (!canvas) return;
		const dpr = Math.min(window.devicePixelRatio || 1, 2);
		canvas.width = Math.max(1, Math.round(canvas.clientWidth * dpr));
		canvas.height = Math.max(1, Math.round(canvas.clientHeight * dpr));
		ctx = canvas.getContext('2d');
		ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
	}

	function draw(dt: number, width: number, height: number): void {
		if (!ctx || !flakeColor) return;
		ctx.clearRect(0, 0, width, height);
		ctx.fillStyle = flakeColor;
		for (const flake of flakes) {
			flake.driftPhase += flake.driftSpeed * dt;
			flake.y += flake.vy * dt;
			const x = flake.x + Math.sin(flake.driftPhase) * flake.driftAmp + WIND * dt;
			if (flake.y - flake.r > height) {
				// Recycle at the top instead of allocating.
				Object.assign(flake, spawnFlake(width, height, true));
				continue;
			}
			ctx.globalAlpha = flake.alpha;
			ctx.beginPath();
			ctx.arc(x, flake.y, flake.r, 0, Math.PI * 2);
			ctx.fill();
		}
		ctx.globalAlpha = 1;
	}

	function paused(): boolean {
		// Hidden tabs are additionally throttled by the browser's rAF clock.
		return document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
	}

	function tick(ts: number): void {
		if (lastTs === 0) lastTs = ts;
		// Clamp so a long freeze (background tab) cannot teleport the snow.
		const dt = Math.min((ts - lastTs) / 1000, 0.05);
		lastTs = ts;
		if (!paused() && canvas) {
			draw(dt, canvas.clientWidth, canvas.clientHeight);
		}
		rafId = requestAnimationFrame(tick);
	}

	function refreshFlakeColor(): void {
		// --snow-rgb is a per-theme design token from app.css; the component
		// never hardcodes a tint.
		const raw = getComputedStyle(document.documentElement).getPropertyValue('--snow-rgb').trim();
		flakeColor = raw ? `rgba(${raw}, 1)` : '';
	}

	// Theme-reactive tint: re-read --snow-rgb on every theme switch.
	$effect(() => {
		void theme.current;
		if (canvas) refreshFlakeColor();
	});

	// Canvas lifecycle: starts when the canvas mounts, cleans up on unmount
	// or when snow is toggled off (the {#if} removes the element).
	$effect(() => {
		const el = canvas;
		if (!el) return;

		ctx = el.getContext('2d');
		resize();
		flakes = Array.from(
			{ length: flakeCount(el.clientWidth) },
			() => spawnFlake(el.clientWidth, el.clientHeight, false)
		);
		refreshFlakeColor();
		lastTs = 0;

		const onResize = (): void => {
			resize();
			flakes = Array.from(
				{ length: flakeCount(el.clientWidth) },
				() => spawnFlake(el.clientWidth, el.clientHeight, false)
			);
		};
		const onVisibility = (): void => {
			// Resume without a time jump after the tab comes back.
			lastTs = 0;
		};

		window.addEventListener('resize', onResize);
		document.addEventListener('visibilitychange', onVisibility);
		rafId = requestAnimationFrame(tick);

		return () => {
			cancelAnimationFrame(rafId);
			window.removeEventListener('resize', onResize);
			document.removeEventListener('visibilitychange', onVisibility);
		};
	});
</script>

{#if snow.enabled}
	<canvas bind:this={canvas} class="pointer-events-none fixed inset-0 -z-10" aria-hidden="true"></canvas>
{/if}
