import { useId, useState } from 'react';
import type { ProgrammeDeal } from '../types/contracts';
import { fuzzySearchProgrammes } from '../utils/programmeSearch';

export function ProgrammeSearchChooser({
  programmes,
  isLoading = false,
  onSelect,
  compact = false,
}: {
  programmes: readonly ProgrammeDeal[];
  isLoading?: boolean;
  onSelect: (programmeId: string) => void;
  compact?: boolean;
}) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const listId = useId();

  const hasQuery = query.trim().length > 0;
  const matches = fuzzySearchProgrammes(programmes, query, compact ? 10 : 15);
  const showDropdown = hasQuery && (!compact || open);
  const activeIndex = matches.length === 0 ? 0 : Math.min(active, matches.length - 1);

  const pick = (programmeId: string) => {
    setQuery('');
    setOpen(false);
    setActive(0);
    onSelect(programmeId);
  };

  const searchBox = (
    <div style={{ position: 'relative', width: compact ? 250 : '100%', maxWidth: compact ? 260 : 560 }}>
      <input
        type="search"
        role="combobox"
        aria-label={compact ? 'Jump to programme' : 'Search programmes'}
        aria-autocomplete="list"
        aria-expanded={showDropdown && matches.length > 0}
        aria-controls={listId}
        aria-activedescendant={
          showDropdown && matches.length > 0 ? `${listId}-prog-${activeIndex}` : undefined
        }
        data-testid={compact ? 'programme-quick-jump-input' : 'programme-search-input'}
        placeholder={
          compact
            ? 'Switch programme…'
            : isLoading
              ? 'Loading programmes…'
              : 'Type cedent, programme, code, peril, or year…'
        }
        autoComplete="off"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setActive(0);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => {
          if (compact) setOpen(false);
        }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.preventDefault();
            setQuery('');
            setOpen(false);
            return;
          }
          if (!showDropdown || matches.length === 0) return;
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            setActive((activeIndex + 1) % matches.length);
          } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setActive((activeIndex - 1 + matches.length) % matches.length);
          } else if (e.key === 'Enter') {
            e.preventDefault();
            pick(matches[activeIndex].programmeId);
          }
        }}
        style={{ width: '100%' }}
      />

      {showDropdown && (
        <ul
          id={listId}
          role="listbox"
          aria-label="Matching programmes"
          data-testid="programme-search-results"
          style={{
            position: compact ? 'absolute' : 'relative',
            zIndex: 45,
            top: compact ? 'calc(100% + 4px)' : undefined,
            left: compact ? 0 : undefined,
            marginTop: compact ? 0 : 8,
            marginBottom: 0,
            padding: 4,
            listStyle: 'none',
            minWidth: '100%',
            width: compact ? 360 : '100%',
            maxWidth: compact ? '90vw' : '100%',
            maxHeight: 320,
            overflowY: 'auto',
            background: 'var(--surface)',
            border: '1px solid var(--border-strong)',
            borderRadius: 8,
            boxShadow: compact ? 'var(--shadow)' : undefined,
          }}
        >
          {matches.length === 0 ? (
            <li
              style={{
                padding: '8px 10px',
                fontSize: 12,
                color: 'var(--text-muted)',
              }}
            >
              {isLoading ? 'Loading programmes…' : `No programmes matching "${query.trim()}"`}
            </li>
          ) : (
            matches.map((p, i) => {
              const selected = i === activeIndex;
              return (
                <li key={p.programmeId} role="presentation">
                  <button
                    type="button"
                    id={`${listId}-prog-${i}`}
                    aria-selected={selected}
                    onMouseEnter={() => setActive(i)}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => pick(p.programmeId)}
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: 10,
                      width: '100%',
                      padding: '7px 10px',
                      border: 0,
                      borderRadius: 6,
                      background: selected ? 'var(--accent-bg)' : 'transparent',
                      color: selected ? 'var(--text-strong)' : 'var(--text)',
                      font: 'inherit',
                      textAlign: 'left',
                      cursor: 'pointer',
                    }}
                  >
                    <span style={{ minWidth: 0 }}>
                      <strong style={{ fontWeight: 600 }}>{p.cedentName}</strong>
                      <span style={{ color: 'var(--text-muted)' }}> — {p.programmeName}</span>
                    </span>
                    <span
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 6,
                        flexShrink: 0,
                        fontSize: 11,
                        color: 'var(--text-faint)',
                      }}
                    >
                      <span>{p.renewalPeriod || p.treatyYear}</span>
                      <span className={`badge status-${String(p.status).toLowerCase()}`}>{p.status}</span>
                    </span>
                  </button>
                </li>
              );
            })
          )}
        </ul>
      )}
    </div>
  );

  if (compact) {
    return searchBox;
  }

  return (
    <div className="card" data-testid="programme-chooser">
      <div className="card-title">
        <span>Load a programme</span>
        {programmes.length > 0 && (
          <span style={{ fontSize: 11.5, fontWeight: 400, color: 'var(--text-muted)' }}>
            {programmes.length} available
          </span>
        )}
      </div>
      {programmes.length === 0 && !isLoading ? <p>No programmes yet.</p> : searchBox}
    </div>
  );
}
