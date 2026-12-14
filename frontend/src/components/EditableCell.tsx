import { useEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';

export interface EditableOption {
  value: string;
  label: string;
}

interface EditableCellProps {
  value: string;
  display: ReactNode;
  ariaLabel: string;
  onCommit: (next: string) => void;
  kind?: 'text' | 'number' | 'date' | 'select';
  options?: EditableOption[];
  inputStyle?: CSSProperties;
  step?: string;
  min?: string;
}

/**
 * A table cell that stays as text until the user double-clicks it.
 * Enter and blur save. Escape restores the previous value.
 */
export function EditableCell({
  value,
  display,
  ariaLabel,
  onCommit,
  kind = 'text',
  options = [],
  inputStyle,
  step,
  min,
}: EditableCellProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(value);
  const inputRef = useRef<HTMLInputElement | HTMLSelectElement>(null);
  const closed = useRef(false);

  useEffect(() => {
    if (!editing) setDraft(value);
  }, [editing, value]);

  useEffect(() => {
    if (!editing) return;
    closed.current = false;
    inputRef.current?.focus();
    if (inputRef.current instanceof HTMLInputElement) inputRef.current.select();
  }, [editing]);

  const close = (save: boolean, next = draft) => {
    if (closed.current) return;
    closed.current = true;
    setEditing(false);
    if (save && next !== value) onCommit(next);
  };

  if (!editing) {
    return (
      <button
        type="button"
        className="editable-cell"
        title="Double-click to edit"
        aria-label={ariaLabel}
        onDoubleClick={() => setEditing(true)}
      >
        {display}
      </button>
    );
  }

  if (kind === 'select') {
    const choices = options.some((option) => option.value === draft)
      ? options
      : [{ value: draft, label: draft || '—' }, ...options];
    return (
      <select
        ref={inputRef as RefObject<HTMLSelectElement>}
        aria-label={ariaLabel}
        title="Double-click to edit"
        value={draft}
        style={inputStyle}
        onChange={(event) => {
          const next = event.target.value;
          setDraft(next);
          close(true, next);
        }}
        onBlur={() => close(true)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.preventDefault();
            close(false);
          }
          if (event.key === 'Enter') {
            event.preventDefault();
            close(true);
          }
        }}
      >
        {choices.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    );
  }

  return (
    <input
      ref={inputRef as RefObject<HTMLInputElement>}
      type={kind === 'text' ? 'text' : kind}
      aria-label={ariaLabel}
      title="Double-click to edit"
      value={draft}
      step={step}
      min={min}
      style={inputStyle}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => close(true)}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          close(false);
        }
        if (event.key === 'Enter') {
          event.preventDefault();
          close(true);
        }
      }}
    />
  );
}
