import { useLayoutEffect, useState } from 'react';

/** True when the box is more than a pixel shorter than its content. */
export function contentOverflowsY(scrollHeight: number, clientHeight: number): boolean {
  return scrollHeight - clientHeight > 1;
}

/**
 * Track whether `el` overflows vertically. A 1px slack ignores subpixel rounding
 * so a menu that fits does not grow a scrollbar. Re-measures on resize and when
 * the element's children change (the sidebar is a fixed viewport height, so a
 * ResizeObserver on the box itself misses text that wraps inside it).
 */
export function useContentOverflowsY(el: HTMLElement | null): boolean {
  const [overflows, setOverflows] = useState(false);

  useLayoutEffect(() => {
    if (!el) {
      setOverflows((prev) => (prev ? false : prev));
      return;
    }

    const update = () => {
      const next = contentOverflowsY(el.scrollHeight, el.clientHeight);
      setOverflows((prev) => (prev === next ? prev : next));
    };

    update();
    window.addEventListener('resize', update);
    const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(update) : null;
    resizeObserver?.observe(el);
    const mutationObserver = typeof MutationObserver !== 'undefined' ? new MutationObserver(update) : null;
    mutationObserver?.observe(el, { childList: true, subtree: true, characterData: true });

    return () => {
      window.removeEventListener('resize', update);
      resizeObserver?.disconnect();
      mutationObserver?.disconnect();
    };
  }, [el]);

  return overflows;
}
