/** Pixel column widths for data tables. A drag locks every header in that row so siblings do not reflow. */

export const MIN_COLUMN_WIDTH = 36;

interface TableWidths {
  widths: Record<string, number>;
  initial: Record<string, number>;
  listeners: Set<() => void>;
  overflowParent?: HTMLElement;
  overflowPrev?: string;
}

const tables = new WeakMap<HTMLTableElement, TableWidths>();

interface Drag {
  table: HTMLTableElement;
  column: string;
  startX: number;
  startW: number;
}

let drag: Drag | null = null;

function bucket(table: HTMLTableElement): TableWidths {
  let found = tables.get(table);
  if (!found) {
    found = { widths: {}, initial: {}, listeners: new Set() };
    tables.set(table, found);
  }
  return found;
}

function headerWidths(row: HTMLTableRowElement): Record<string, number> {
  const widths: Record<string, number> = {};
  let index = 0;
  for (const cell of row.children) {
    if (!(cell instanceof HTMLTableCellElement)) continue;
    const id = cell.getAttribute('data-col') || `__col${index}`;
    if (!cell.getAttribute('data-col')) cell.setAttribute('data-col', id);
    const measured = Math.round(cell.getBoundingClientRect().width);
    widths[id] = measured > 0 ? measured : MIN_COLUMN_WIDTH;
    index += 1;
  }
  return widths;
}

function lockMeasured(table: HTMLTableElement, row: HTMLTableRowElement, column: string): number {
  const state = bucket(table);
  const measured = headerWidths(row);
  if (Object.keys(state.initial).length === 0) state.initial = { ...measured };
  for (const [id, width] of Object.entries(measured)) {
    if (state.initial[id] == null) state.initial[id] = width;
    if (state.widths[id] == null) state.widths[id] = width;
  }
  if (state.widths[column] == null) {
    state.widths[column] = measured[column] ?? MIN_COLUMN_WIDTH;
    state.initial[column] = state.initial[column] ?? state.widths[column];
  }
  return state.widths[column];
}

function publish(table: HTMLTableElement) {
  const state = tables.get(table);
  if (!state) return;
  const sum = Object.values(state.widths).reduce((total, width) => total + width, 0);
  if (sum > 0) {
    table.style.setProperty('--rl-col-sum', `${sum}px`);
    const parent = table.parentElement;
    if (parent && !state.overflowParent) {
      const overflow = getComputedStyle(parent).overflowX;
      if (overflow === 'visible') {
        state.overflowParent = parent;
        state.overflowPrev = parent.style.overflowX;
        parent.style.overflowX = 'auto';
      }
    }
  } else {
    table.style.removeProperty('--rl-col-sum');
    if (state.overflowParent) {
      state.overflowParent.style.overflowX = state.overflowPrev ?? '';
      state.overflowParent = undefined;
      state.overflowPrev = undefined;
    }
  }
  state.listeners.forEach((listener) => listener());
}

function clearWidths(table: HTMLTableElement) {
  const state = tables.get(table);
  if (!state) return;
  state.widths = {};
  state.initial = {};
  publish(table);
}

export function columnWidth(table: HTMLTableElement | null, column: string): number | undefined {
  if (!table) return undefined;
  const width = tables.get(table)?.widths[column];
  return width == null ? undefined : width;
}

export function subscribeColumnWidths(table: HTMLTableElement, listener: () => void): () => void {
  const state = bucket(table);
  state.listeners.add(listener);
  return () => state.listeners.delete(listener);
}

function onMove(event: PointerEvent | MouseEvent) {
  if (!drag) return;
  const state = tables.get(drag.table);
  if (!state) return;
  const next = Math.max(MIN_COLUMN_WIDTH, Math.round(drag.startW + (event.clientX - drag.startX)));
  if (state.widths[drag.column] === next) return;
  state.widths[drag.column] = next;
  publish(drag.table);
}

function endDrag() {
  drag = null;
  document.body.classList.remove('col-resizing');
  window.removeEventListener('pointermove', onMove);
  window.removeEventListener('mousemove', onMove);
  window.removeEventListener('pointerup', endDrag);
  window.removeEventListener('mouseup', endDrag);
  window.removeEventListener('pointercancel', endDrag);
}

export function beginColumnResize(th: HTMLTableCellElement, column: string, clientX: number) {
  const table = th.closest('table');
  const row = th.parentElement;
  if (!table || !(row instanceof HTMLTableRowElement)) return;
  const startW = lockMeasured(table, row, column);
  drag = { table, column, startX: clientX, startW };
  document.body.classList.add('col-resizing');
  window.addEventListener('pointermove', onMove);
  window.addEventListener('mousemove', onMove);
  window.addEventListener('pointerup', endDrag);
  window.addEventListener('mouseup', endDrag);
  window.addEventListener('pointercancel', endDrag);
  publish(table);
}

/** Keyboard nudge. Locks the row on the first nudge, the same way a drag does. */
export function nudgeColumnWidth(th: HTMLTableCellElement, column: string, delta: number) {
  const table = th.closest('table');
  const row = th.parentElement;
  if (!table || !(row instanceof HTMLTableRowElement)) return;
  const state = bucket(table);
  const current = lockMeasured(table, row, column);
  state.widths[column] = Math.max(MIN_COLUMN_WIDTH, Math.round(current + delta));
  publish(table);
}

/** Double-click restores this column. When every column is back to its start width, the table returns to auto layout. */
export function resetColumnWidth(th: HTMLTableCellElement, column: string) {
  const table = th.closest('table');
  if (!table) return;
  const state = tables.get(table);
  if (!state || state.initial[column] == null) return;
  const alreadyInitial = Object.entries(state.widths).every(([id, width]) => width === state.initial[id]);
  if (alreadyInitial) {
    clearWidths(table);
    return;
  }
  state.widths[column] = state.initial[column];
  const restored = Object.entries(state.widths).every(([id, width]) => width === state.initial[id]);
  if (restored) clearWidths(table);
  else publish(table);
}
