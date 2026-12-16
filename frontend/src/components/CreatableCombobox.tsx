import { useId, useRef, useState, type CSSProperties } from 'react';

export function CreatableCombobox({
  label,
  value,
  options,
  onChange,
  onCreate,
  disabled = false,
  labelStyle,
}: {
  label: string;
  value: string;
  options: readonly string[];
  onChange: (next: string) => void;
  onCreate?: (name: string) => Promise<void> | void;
  disabled?: boolean;
  labelStyle?: CSSProperties;
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const focusValue = useRef(value);
  const listId = useId();
  const query = value.trim();
  const queryKey = query.toLowerCase();
  const filtered = options.filter((name) => !queryKey || name.toLowerCase().includes(queryKey));
  const exact = options.some((name) => name.toLowerCase() === queryKey);
  const showAdd = Boolean(onCreate) && query.length > 0 && !exact;
  const rows = [
    ...filtered.map((name) => ({ key: name, label: name, value: name, create: false })),
    ...(showAdd ? [{ key: `add:${query}`, label: `Add “${query}”`, value: query, create: true }] : []),
  ];
  const showing = open && !disabled && rows.length > 0;
  const activeIndex = rows.length === 0 ? 0 : Math.min(active, rows.length - 1);

  const commit = async (nextRaw: string, create: boolean) => {
    const next = nextRaw.trim();
    if (!next || disabled) return;
    const existing = options.find((name) => name.toLowerCase() === next.toLowerCase());
    const resolved = existing ?? next;
    onChange(resolved);
    setOpen(false);
    if (create && !existing && onCreate) await onCreate(resolved);
  };

  return (
    <label style={labelStyle ?? { fontSize: 11, color: 'var(--text-muted)' }}>
      {label}
      <div className={`cedent-suggest full${showing ? ' open' : ''}`} style={{ marginTop: 3 }}>
        <input
          role="combobox"
          aria-label={label}
          aria-autocomplete="list"
          aria-expanded={showing}
          aria-controls={listId}
          aria-activedescendant={showing ? `${listId}-opt-${activeIndex}` : undefined}
          autoComplete="off"
          disabled={disabled}
          value={value}
          style={{ width: '100%' }}
          onChange={(event) => {
            onChange(event.target.value);
            setActive(0);
            setOpen(true);
          }}
          onFocus={() => {
            focusValue.current = value;
            setOpen(true);
          }}
          onBlur={() => {
            setOpen(false);
            if (disabled) return;
            if (value.trim().toLowerCase() === focusValue.current.trim().toLowerCase()) return;
            void commit(value, true);
          }}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown' && rows.length > 0) {
              event.preventDefault();
              setOpen(true);
              setActive((activeIndex + 1) % rows.length);
            } else if (event.key === 'ArrowUp' && rows.length > 0) {
              event.preventDefault();
              setActive((activeIndex - 1 + rows.length) % rows.length);
            } else if (event.key === 'Enter') {
              event.preventDefault();
              const row = rows[activeIndex];
              if (showing && row) void commit(row.value, row.create);
              else void commit(value, true);
            } else if (event.key === 'Escape') {
              setOpen(false);
            }
          }}
        />
        {showing && (
          <ul id={listId} role="listbox" aria-label={label} className="cedent-suggest-list">
            {rows.map((row, index) => (
              <li key={row.key} role="presentation">
                <button
                  type="button"
                  id={`${listId}-opt-${index}`}
                  role="option"
                  aria-selected={index === activeIndex}
                  className={index === activeIndex ? 'active' : undefined}
                  onMouseEnter={() => setActive(index)}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => void commit(row.value, row.create)}
                >
                  {row.label}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </label>
  );
}
