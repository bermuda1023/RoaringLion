import type { ReactNode } from 'react';
import type { TableSort } from '../utils/tableSort';

/** Column head that sorts its table. A second click reverses the direction. */
export function SortableTh({
  column,
  sort,
  onSort,
  className,
  title,
  children,
  onMouseDown,
}: {
  column: string;
  sort: TableSort | null;
  onSort: (column: string) => void;
  className?: string;
  title?: string;
  children: ReactNode;
  /** When the header is also a drag handle, the sort button stops the drag. */
  onMouseDown?: (event: React.MouseEvent<HTMLTableCellElement>) => void;
}) {
  const active = sort?.column === column;
  const numeric = className?.split(/\s+/).includes('num') ?? false;
  return (
    <th
      className={className}
      data-col={column}
      title={title}
      aria-sort={active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
      onMouseDown={onMouseDown}
    >
      <button
        type="button"
        className={`th-sort${numeric ? ' num' : ''}`}
        onMouseDown={(event) => event.stopPropagation()}
        onClick={() => onSort(column)}
      >
        <span>{children}</span>
        {active && (
          <span className="th-sort-mark" aria-hidden="true">
            {sort.dir === 'asc' ? '▲' : '▼'}
          </span>
        )}
      </button>
    </th>
  );
}
