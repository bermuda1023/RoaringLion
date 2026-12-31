import { useState, type FormEvent, type ReactNode } from 'react';

/**
 * Simple front-door password box for the demo site.
 *
 * This is NOT security: the password sits in the browser bundle and anyone
 * can read it. It only keeps casual visitors out. Real access control is the
 * API sign-in (KRAKEN_AUTH_MODE).
 */
export const GATE_PASSWORD = '1023';
export const GATE_STORAGE_KEY = 'kraken.gate.unlocked';

function readUnlocked(): boolean {
  try {
    return window.localStorage.getItem(GATE_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

function rememberUnlocked(): void {
  try {
    window.localStorage.setItem(GATE_STORAGE_KEY, '1');
  } catch {
    // Private browsing can refuse storage; the gate then asks again next visit.
  }
}

export function PasswordGate({ children }: { children: ReactNode }) {
  const [unlocked, setUnlocked] = useState(readUnlocked);
  const [value, setValue] = useState('');
  const [wrong, setWrong] = useState(false);

  if (unlocked) return <>{children}</>;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (value.trim() === GATE_PASSWORD) {
      rememberUnlocked();
      setUnlocked(true);
    } else {
      setWrong(true);
      setValue('');
    }
  };

  return (
    <main className="password-gate">
      <form className="password-gate__card" onSubmit={submit}>
        <h1 className="password-gate__title">Kraken</h1>
        <label className="password-gate__label" htmlFor="password-gate-input">
          Password
        </label>
        <input
          id="password-gate-input"
          className="password-gate__input"
          type="password"
          autoFocus
          autoComplete="off"
          value={value}
          aria-invalid={wrong}
          aria-describedby="password-gate-hint"
          onChange={(event) => {
            setValue(event.target.value);
            if (event.target.value) setWrong(false);
          }}
        />
        <button className="password-gate__button" type="submit">
          Enter
        </button>
        {wrong && (
          <p className="password-gate__error" role="alert">
            Wrong password.
          </p>
        )}
        <p className="password-gate__hint" id="password-gate-hint">
          Ask James for password
        </p>
      </form>
    </main>
  );
}
