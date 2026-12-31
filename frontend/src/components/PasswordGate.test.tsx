// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { GATE_STORAGE_KEY, PasswordGate } from './PasswordGate';

function renderGate() {
  return render(
    <PasswordGate>
      <div>secret workbench</div>
    </PasswordGate>,
  );
}

describe('PasswordGate', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('hides the site and tells the visitor who to ask', () => {
    renderGate();
    expect(screen.queryByText('secret workbench')).toBeNull();
    expect(screen.getByText('Ask James for password')).toBeTruthy();
    expect(screen.getByLabelText('Password')).toBeTruthy();
  });

  it('keeps the site hidden on a wrong password', () => {
    renderGate();
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: '0000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Enter' }));
    expect(screen.queryByText('secret workbench')).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('Wrong password');
    expect(window.localStorage.getItem(GATE_STORAGE_KEY)).toBeNull();
  });

  it('clears the box after a wrong password', () => {
    renderGate();
    const input = screen.getByLabelText('Password') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '9999' } });
    fireEvent.submit(input.closest('form')!);
    expect(input.value).toBe('');
    expect(screen.getByRole('alert')).toBeTruthy();
  });

  it('still works when the browser refuses storage', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    renderGate();
    expect(screen.queryByText('secret workbench')).toBeNull();
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: '1023' } });
    fireEvent.click(screen.getByRole('button', { name: 'Enter' }));
    expect(screen.getByText('secret workbench')).toBeTruthy();
  });

  it('opens the site on the right password and remembers it', () => {
    const first = renderGate();
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: '1023' } });
    fireEvent.click(screen.getByRole('button', { name: 'Enter' }));
    expect(screen.getByText('secret workbench')).toBeTruthy();
    expect(window.localStorage.getItem(GATE_STORAGE_KEY)).toBe('1');

    first.unmount();
    renderGate();
    expect(screen.getByText('secret workbench')).toBeTruthy();
    expect(screen.queryByLabelText('Password')).toBeNull();
  });
});
