import { useEffect, useRef } from 'react';

interface InkFieldProps {
  reduced: boolean;
}

/**
 * Living ink behind the hero: bathymetry, a bioluminescent eye, and arms
 * that read as both a cyclone and a kraken. One static frame when motion
 * is reduced. The canvas never covers the headline with a full-page scrim.
 */
export function InkField({ reduced }: InkFieldProps) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return undefined;
    let context: CanvasRenderingContext2D | null = null;
    try {
      context = canvas.getContext('2d');
    } catch {
      context = null;
    }
    if (!context) return undefined;

    let frame = 0;
    let alive = true;

    const resize = () => {
      const parent = canvas.parentElement;
      if (!parent) return;
      const bounds = parent.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const width = Math.max(1, Math.floor(bounds.width * dpr));
      const height = Math.max(1, Math.floor(bounds.height * dpr));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
    };

    const paint = (time: number) => {
      const width = canvas.width;
      const height = canvas.height;
      const drift = reduced ? 0.4 : time * 0.00012;
      context.clearRect(0, 0, width, height);
      context.fillStyle = '#071418';
      context.fillRect(0, 0, width, height);

      const depth = context.createLinearGradient(0, 0, 0, height);
      depth.addColorStop(0, '#071418');
      depth.addColorStop(0.55, '#082228');
      depth.addColorStop(1, '#06181c');
      context.fillStyle = depth;
      context.fillRect(0, 0, width, height);

      context.lineCap = 'round';
      context.lineJoin = 'round';
      for (let band = 0; band < 8; band += 1) {
        context.beginPath();
        const baseline = height * (0.16 + band * 0.09);
        for (let x = 0; x <= width; x += 16) {
          const y =
            baseline +
            Math.sin(x * 0.0032 + drift * 2.2 + band * 0.7) * height * 0.018 +
            Math.sin(x * 0.0011 - drift * 1.3 + band) * height * 0.028;
          if (x === 0) context.moveTo(x, y);
          else context.lineTo(x, y);
        }
        context.strokeStyle = `rgba(30, 181, 166, ${0.07 + (band % 3) * 0.035})`;
        context.lineWidth = Math.max(1, width / 900);
        context.stroke();
      }

      const originX = width * 0.74;
      const originY = height * 0.7;
      const reach = Math.min(width, height);
      for (let arm = 0; arm < 6; arm += 1) {
        context.beginPath();
        const spread = -2.55 + arm * 0.48;
        const steps = 42;
        for (let step = 0; step < steps; step += 1) {
          const p = step / (steps - 1);
          const curl = spread + Math.sin(drift * 0.9 + arm * 0.8 + p * 3.1) * (0.22 + p * 0.28);
          const length = reach * (0.06 + p * (0.42 + arm * 0.035));
          const x =
            originX +
            Math.cos(curl) * length * -1 +
            Math.sin(p * 9 + drift * 1.6 + arm) * reach * 0.012 * p;
          const y = originY + Math.sin(curl) * length * 0.62 - p * height * (0.16 + arm * 0.012);
          if (step === 0) context.moveTo(x, y);
          else context.lineTo(x, y);
        }
        const bright = arm === 2;
        context.strokeStyle = bright ? 'rgba(126, 240, 228, 0.55)' : `rgba(24, 150, 140, ${0.22 + arm * 0.04})`;
        context.lineWidth = Math.max(1.2, (bright ? 2.6 : 1.7) * (width / 1400));
        context.stroke();
      }

      const glow = context.createRadialGradient(originX, originY, 0, originX, originY, reach * 0.22);
      glow.addColorStop(0, 'rgba(232, 255, 252, 0.92)');
      glow.addColorStop(0.18, 'rgba(126, 240, 228, 0.45)');
      glow.addColorStop(0.45, 'rgba(30, 181, 166, 0.12)');
      glow.addColorStop(1, 'rgba(30, 181, 166, 0)');
      context.fillStyle = glow;
      context.beginPath();
      context.arc(originX, originY, reach * 0.22, 0, Math.PI * 2);
      context.fill();

      if (!reduced && alive) frame = requestAnimationFrame(paint);
    };

    resize();
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver === 'function' && canvas.parentElement) {
      observer = new ResizeObserver(() => {
        resize();
        if (reduced) paint(0);
      });
      observer.observe(canvas.parentElement);
    }
    frame = requestAnimationFrame(paint);

    return () => {
      alive = false;
      cancelAnimationFrame(frame);
      observer?.disconnect();
    };
  }, [reduced]);

  return <canvas ref={ref} className="ink-field" aria-hidden="true" />;
}
