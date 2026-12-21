import { useEffect, useState } from 'react';
import { rememberAuditName, rememberedAuditName, subscribeAuditName } from './rememberedName';

/** The current optional name, always visible, changed with one click. */
export function ActorNameControl() {
  const [name, setName] = useState(rememberedAuditName);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(name);

  useEffect(() => subscribeAuditName(() => setName(rememberedAuditName())), []);

  const open = () => {
    setDraft(name);
    setEditing(true);
  };

  const save = () => {
    rememberAuditName(draft);
    setName(rememberedAuditName());
    setEditing(false);
  };

  return (
    <div data-testid="actor-name" style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
      {editing ? (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            save();
          }}
          style={{ display: 'flex', gap: 6, alignItems: 'center' }}
        >
          <input
            aria-label="Your name"
            value={draft}
            autoFocus
            onChange={(event) => setDraft(event.target.value)}
            placeholder="Name, optional"
            style={{ width: 160 }}
          />
          <button type="submit" className="btn">
            Save name
          </button>
          <button type="button" className="btn btn-ghost" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </form>
      ) : (
        <button type="button" className="btn btn-ghost" onClick={open} data-testid="actor-name-button">
          {name ? name : 'Name not set'}
        </button>
      )}
      <span style={{ color: 'var(--text-muted)' }}>{name ? 'unverified' : 'optional, unverified'}</span>
    </div>
  );
}
