import { useId, useState } from 'react';
import { cedentNameSuggestions } from '../utils/cedentSuggestions';

export function CedentSuggestInput({
  value,
  onChange,
  storedNames,
}: {
  value: string;
  onChange: (next: string) => void;
  storedNames: readonly string[];
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const listId = useId();
  const matches = cedentNameSuggestions(storedNames, value);
  const showing = open && matches.length > 0;
  const activeIndex = matches.length === 0 ? 0 : Math.min(active, matches.length - 1);
  const query = value.trim();

  const pick = (name: string) => {
    onChange(name);
    setOpen(false);
    setActive(0);
  };

  return (
    <div className={`cedent-suggest${showing ? ' open' : ''}`}>
      <input
        role="combobox"
        aria-label="Cedent / Counterparty"
        aria-autocomplete="list"
        aria-expanded={showing}
        aria-controls={listId}
        aria-activedescendant={showing ? `${listId}-opt-${activeIndex}` : undefined}
        placeholder="Cedent / Counterparty"
        autoComplete="off"
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          setActive(0);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          if (!showing) return;
          if (e.key === 'ArrowDown') {
            e.preventDefault();
            setActive((activeIndex + 1) % matches.length);
          } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setActive((activeIndex - 1 + matches.length) % matches.length);
          } else if (e.key === 'Enter') {
            e.preventDefault();
            pick(matches[activeIndex]);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            setOpen(false);
          }
        }}
      />
      {showing && (
        <ul id={listId} role="listbox" aria-label="Stored cedents" className="cedent-suggest-list">
          {matches.map((name, i) => {
            const matched = query.length > 0 && name.toLowerCase().startsWith(query.toLowerCase());
            const cut = matched ? query.length : 0;
            return (
              <li key={name} role="presentation">
                <button
                  type="button"
                  id={`${listId}-opt-${i}`}
                  role="option"
                  aria-label={name}
                  aria-selected={i === activeIndex}
                  className={i === activeIndex ? 'active' : undefined}
                  onMouseEnter={() => setActive(i)}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => pick(name)}
                >
                  {cut > 0 ? (
                    <>
                      <span className="cedent-suggest-match">{name.slice(0, cut)}</span>
                      {name.slice(cut)}
                    </>
                  ) : (
                    name
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
