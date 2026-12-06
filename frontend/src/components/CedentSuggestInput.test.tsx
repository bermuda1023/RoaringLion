// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { CedentSuggestInput } from './CedentSuggestInput';

afterEach(cleanup);

function Harness({ storedNames, initial = '' }: { storedNames: string[]; initial?: string }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <CedentSuggestInput value={value} onChange={setValue} storedNames={storedNames} />
      <input aria-label="Programme Name" value="Separate programme" readOnly />
    </>
  );
}

describe('CedentSuggestInput', () => {
  const stored = ['Harborline Mutual', 'Harborline Mutual', 'Harbor Line Re'];

  it('fills the exact stored string when a suggestion is picked', () => {
    render(<Harness storedNames={stored} />);
    const field = screen.getByRole('combobox', { name: 'Cedent / Counterparty' });
    fireEvent.change(field, { target: { value: 'harborl' } });
    fireEvent.click(screen.getByRole('option', { name: 'Harborline Mutual' }));
    expect((field as HTMLInputElement).value).toBe('Harborline Mutual');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect((screen.getByLabelText('Programme Name') as HTMLInputElement).value).toBe('Separate programme');
  });

  it('leaves a new spelling in the field when the list is dismissed', () => {
    render(<Harness storedNames={stored} />);
    const field = screen.getByRole('combobox', { name: 'Cedent / Counterparty' });
    fireEvent.change(field, { target: { value: 'Harborline Mutuel' } });
    expect(screen.queryByRole('option')).toBeNull();
    fireEvent.blur(field);
    expect((field as HTMLInputElement).value).toBe('Harborline Mutuel');
  });

  it('keeps a typed prefix when focus leaves without a pick', () => {
    render(<Harness storedNames={['Alpha Re', 'Alpine Mutual']} />);
    const field = screen.getByRole('combobox', { name: 'Cedent / Counterparty' });
    fireEvent.change(field, { target: { value: 'Alp' } });
    expect(screen.getByRole('option', { name: 'Alpha Re' })).toBeTruthy();
    fireEvent.blur(field);
    expect((field as HTMLInputElement).value).toBe('Alp');
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('selects the highlighted stored name from the keyboard', () => {
    render(<Harness storedNames={['Alpha Re', 'Alpine Mutual']} />);
    const field = screen.getByRole('combobox', { name: 'Cedent / Counterparty' });
    fireEvent.change(field, { target: { value: 'Al' } });
    expect(screen.getAllByRole('option').map((option) => option.textContent)).toEqual(['Alpha Re', 'Alpine Mutual']);
    fireEvent.keyDown(field, { key: 'ArrowDown' });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect((field as HTMLInputElement).value).toBe('Alpine Mutual');
  });
});
