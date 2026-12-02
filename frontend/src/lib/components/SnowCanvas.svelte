<script lang="ts">
	import { theme } from '$lib/stores/theme.svelte';
	import { snow } from '$lib/stores/snow.svelte';

	// Brief (Stage 16B): 3 DEPTH layers, ≤55 flakes total, 60 FPS,
	// DPR-aware, pause on prefers-reduced-motion and hidden tabs, destroy
	// on unmount, fixed BEHIND the content. Far flakes are soft/blurred
	// (baked into the sprite once) with the lowest alpha; near flakes are
	// crisp, bigger and faster. Sway is a per-flake sine drift.
	const MAX_FLAKES = 55;
	const BASE_SPEED = 14; // px/s for the smallest far flake; scales with size
	const WIND = 8; // px/s of global horizontal drift

	interface Layer {
		/** Share of the total budget (sums to 1). */
		share: number;
		rMin: number;
		rMax: number;
		/** Alpha range — the far layer is the faintest. */
		aMin: number;
		aMax: number;
		/** Sprite blur radius (sprite pixels) — far = soft, near = crisp. */
		blur: number;
	}

	const LAYERS: Layer[] = [
		{ share: 0.45, rMin: 0.8, rMax: 1.6, aMin: 0.1, aMax: 0.22, blur: 1.2 },
		{ share: 0.33, rMin: 1.6, rMax: 2.6, aMin: 0.3, aMax: 0.5, blur: 0.4 },
		{ share: 0.22, rMin: 2.6, rMax: 4.2, aMin: 0.5, aMax: 0.85, blur: 0 }
	];

	interface Flake {
		layer: number;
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
	// Pre-rendered soft sprites per layer (the blur is baked once, so the
	// per-frame cost stays a cheap drawImage — 60 FPS budget) plus the
	// sprite's opaque core radius, for exact size mapping.
	let sprites: Array<HTMLCanvasElement | null> = [];
	let spriteCore: number[] = [];
	// Set from the --snow-rgb design token (app.css) before the first frame;
	// empty means "token unreadable" and drawing is skipped.
	let flakeColor = '';
	let rafId = 0;
	let lastTs = 0;

	function flakeCount(width: number): number {
		// Lighter on phones, capped at 55 everywhere (brief).
		return Math.min(MAX_FLAKES, Math.round(width / 22) + 18);
	}

	function pickLayer(): number {
		const roll = Math.random();
		let acc = 0;
		for (let i = 0; i < LAYERS.length; i++) {
			acc += LAYERS[i].share;
			if (roll < acc) return i;
		}
		return LAYERS.length - 1;
	}

	function spawnFlake(width: number, height: number, fromTop: boolean): Flake {
		const layer = pickLayer();
		const spec = LAYERS[layer];
		const r = spec.rMin + Math.random() * (spec.rMax - spec.rMin);
		const depth = (r - spec.rMin) / (spec.rMax - spec.rMin || 1);
		return {
			layer,
			x: Math.random() * width,
			y: fromTop ? -spec.rMax : Math.random() * height,
			r,
			vy: BASE_SPEED * (0.5 + (r / 4.2) * 2.2),
			driftAmp: (6 + Math.random() * 26) * (0.6 + depth * 0.6),
			driftPhase: Math.random() * Math.PI * 2,
			driftSpeed: 0.4 + Math.random() * 0.8,
			alpha: spec.aMin + Math.random() * (spec.aMax - spec.aMin)
		};
	}

	/** One soft radial sprite per layer, tinted with the current theme token. */
	function buildSprites(): void {
		sprites = LAYERS.map((spec) => {
			const size = 32;
			const core = Math.max(2, size / 2 - spec.blur);
			spriteCore[LAYERS.indexOf(spec)] = core;
			const sprite = document.createElement('canvas');
			sprite.width = size;
			sprite.height = size;
			const sctx = sprite.getContext('2d');
			if (sctx === null || !flakeColor) return sprite;
			const gradient = sctx.createRadialGradient(
				size / 2,
				size / 2,
				Math.max(0.5, core * 0.4),
				size / 2,
				size / 2,
				core
			);
			gradient.addColorStop(0, `rgba(${flakeColor}, 1)`);
			gradient.addColorStop(0.7, `rgba(${flakeColor}, 0.75)`);
			gradient.addColorStop(1, `rgba(${flakeColor}, 0)`);
			sctx.fillStyle = gradient;
			sctx.beginPath();
			sctx.arc(size / 2, size / 2, core, 0, Math.PI * 2);
			sctx.fill();
			return sprite;
		});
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
		for (const flake of flakes) {
			flake.driftPhase += flake.driftSpeed * dt;
			flake.y += flake.vy * dt;
			const x = flake.x + Math.sin(flake.driftPhase) * flake.driftAmp + WIND * dt;
			if (flake.y - flake.r > height) {
				// Recycle at the top instead of allocating.
				Object.assign(flake, spawnFlake(width, height, true));
				continue;
			}
			const sprite = sprites[flake.layer];
			// The sprite's opaque core maps to exactly flake.r; the gradient
			// tail adds the soft padding.
			const d = flake.r * (32 / spriteCore[flake.layer]);
			ctx.globalAlpha = flake.alpha;
			if (sprite !== null) {
				ctx.drawImage(sprite, x - d / 2, flake.y - d / 2, d, d);
			} else {
				ctx.fillStyle = `rgba(${flakeColor}, 1)`;
				ctx.beginPath();
				ctx.arc(x, flake.y, flake.r, 0, Math.PI * 2);
				ctx.fill();
			}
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
		flakeColor = raw ? raw : '';
		buildSprites();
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
