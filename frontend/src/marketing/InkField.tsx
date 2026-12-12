import { useEffect, useRef } from 'react';

interface InkFieldProps {
  reduced: boolean;
}

/**
 * Living water behind the hero. Swell and a slow current stay under the
 * headline and under the coastal storm. One static frame when motion is reduced.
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

      const reach = Math.min(width, height);
      const currentX = width * 0.3;
      const currentY = height * 0.82;
      for (let arm = 0; arm < 3; arm += 1) {
        context.beginPath();
        const steps = 32;
        for (let step = 0; step < steps; step += 1) {
          const p = step / (steps - 1);
          const angle = -0.55 + arm * 0.48 + Math.sin(drift * 0.8 + arm + p * 2.4) * 0.22;
          const length = reach * (0.05 + p * 0.42);
          const x = currentX + Math.cos(angle) * length;
          const y = currentY + Math.sin(angle) * length * 0.32 - p * height * 0.04;
          if (step === 0) context.moveTo(x, y);
          else context.lineTo(x, y);
        }
        context.strokeStyle = `rgba(30, 181, 166, ${0.07 + arm * 0.035})`;
        context.lineWidth = Math.max(7, width / 220);
        context.stroke();
      }

      const glow = context.createRadialGradient(currentX, currentY, 0, currentX, currentY, reach * 0.34);
      glow.addColorStop(0, 'rgba(30, 181, 166, 0.14)');
      glow.addColorStop(1, 'rgba(30, 181, 166, 0)');
      context.fillStyle = glow;
      context.beginPath();
      context.arc(currentX, currentY, reach * 0.34, 0, Math.PI * 2);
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
