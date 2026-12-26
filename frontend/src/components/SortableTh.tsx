import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import {
  beginColumnResize,
  columnWidth,
  nudgeColumnWidth,
  resetColumnWidth,
  subscribeColumnWidths,
} from '../utils/columnResize';
import type { TableSort } from '../utils/tableSort';

function emptyLabel(children: ReactNode): boolean {
  if (children == null || children === false || children === true) return true;
  if (typeof children === 'string' || typeof children === 'number') return String(children).trim() === '';
  if (Array.isArray(children)) return children.length === 0 || children.every(emptyLabel);
  return false;
}

function labelOf(children: ReactNode, column: string): string {
  if (typeof children === 'string' && children.trim()) return children.trim();
  if (typeof children === 'number') return String(children);
  return column;
}

/** Column head that sorts its table. A second click reverses the direction. Drag the right edge to resize. */
export function SortableTh({
  column,
  sort,
  onSort,
  className,
  title,
  children,
  onMouseDown,
  style,
  resizable,
  sortable = true,
  splitSort = false,
  rowSpan,
}: {
  column: string;
  sort: TableSort | null;
  onSort: (column: string) => void;
  className?: string;
  title?: string;
  children: ReactNode;
  /** When the header is also a drag handle, the sort button stops the drag. */
  onMouseDown?: (event: React.MouseEvent<HTMLTableCellElement>) => void;
  style?: CSSProperties;
  /** Checkbox and chevron columns stay fixed. Data columns resize unless this is false. */
  resizable?: boolean;
  /** Set false for a utility column that should not reorder rows. */
  sortable?: boolean;
  /** Header already contains buttons. Sort is a sibling control so those buttons stay valid. */
  splitSort?: boolean;
  rowSpan?: number;
}) {
  const thRef = useRef<HTMLTableCellElement>(null);
  const labelId = useId();
  const [width, setWidth] = useState<number | undefined>(undefined);
  const allowResize = resizable ?? !emptyLabel(children);
  const active = sortable && sort?.column === column;
  const numeric = className?.split(/\s+/).includes('num') ?? false;
  const label = labelOf(children, column);
  const named = sortable && !splitSort;

  useEffect(() => {
    const table = thRef.current?.closest('table');
    if (!table) return;
    const sync = () => setWidth(columnWidth(table, column));
    sync();
    return subscribeColumnWidths(table, sync);
  }, [column]);

  useLayoutEffect(() => {
    const th = thRef.current;
    const table = th?.closest('table');
    const row = th?.parentElement;
    if (!th || !table || !row) return;
    const cols = table.querySelectorAll(':scope > colgroup > col');
    if (cols.length === 0) return;
    const index = Array.prototype.indexOf.call(row.children, th);
    const col = cols[index] as HTMLElement | undefined;
    if (!col) return;
    if (width != null) {
      if (!col.dataset.rlWidth) col.dataset.rlPrev = col.style.width;
      col.style.width = `${width}px`;
      col.dataset.rlWidth = '1';
      return;
    }
    if (col.dataset.rlWidth) {
      const previous = col.dataset.rlPrev ?? '';
      if (previous) col.style.width = previous;
      else col.style.removeProperty('width');
      delete col.dataset.rlWidth;
      delete col.dataset.rlPrev;
    }
  }, [width]);

  const sized: CSSProperties | undefined =
    width != null ? { ...style, width, minWidth: width, maxWidth: width } : style;

  return (
    <th
      ref={thRef}
      className={[className, allowResize ? 'th-resizable' : ''].filter(Boolean).join(' ') || undefined}
      data-col={column}
      title={title}
      aria-labelledby={named ? labelId : undefined}
      aria-sort={sortable ? (active ? (sort?.dir === 'asc' ? 'ascending' : 'descending') : 'none') : undefined}
      onMouseDown={onMouseDown}
      rowSpan={rowSpan}
      style={sized}
    >
      {sortable && splitSort ? (
        <>
          {children}
          <button
            type="button"
            className={`th-sort${numeric ? ' num' : ''}`}
            aria-label={`Sort ${label}`}
            onMouseDown={(event) => event.stopPropagation()}
            onClick={() => onSort(column)}
          >
            <span className="th-sort-mark" aria-hidden="true">
              {active ? (sort?.dir === 'asc' ? '▲' : '▼') : '↕'}
            </span>
          </button>
        </>
      ) : sortable ? (
        <button
          type="button"
          className={`th-sort${numeric ? ' num' : ''}`}
          onMouseDown={(event) => event.stopPropagation()}
          onClick={() => onSort(column)}
        >
          <span id={labelId}>{children}</span>
          {active && (
            <span className="th-sort-mark" aria-hidden="true">
              {sort?.dir === 'asc' ? '▲' : '▼'}
            </span>
          )}
        </button>
      ) : (
        children
      )}
      {allowResize && (
        <span
          role="separator"
          aria-orientation="vertical"
          aria-label={`Resize ${label} column`}
          title="Drag to resize. Double-click to reset."
          tabIndex={0}
          className="col-resize-handle"
          onPointerDown={(event) => {
            event.preventDefault();
            event.stopPropagation();
            const th = thRef.current;
            if (th) beginColumnResize(th, column, event.clientX);
          }}
          onMouseDown={(event) => {
            event.preventDefault();
            event.stopPropagation();
            const th = thRef.current;
            if (th) beginColumnResize(th, column, event.clientX);
          }}
          onClick={(event) => event.stopPropagation()}
          onDoubleClick={(event) => {
            event.preventDefault();
            event.stopPropagation();
            const th = thRef.current;
            if (th) resetColumnWidth(th, column);
          }}
          onKeyDown={(event) => {
            const th = thRef.current;
            if (!th) return;
            if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
              event.preventDefault();
              nudgeColumnWidth(th, column, event.key === 'ArrowRight' ? 16 : -16);
            }
          }}
        />
      )}
    </th>
  );
}
