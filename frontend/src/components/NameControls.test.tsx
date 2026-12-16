// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CreatableCombobox } from './CreatableCombobox';
import { CreditRatingSelect, StrictNameSelect } from './StrictNameSelect';
import { contactsForPlacingBroker } from '../settings/directory';

afterEach(cleanup);

function BrokerField({
  onCreate,
  options = ['Aon Re', 'Guy Carpenter'],
}: {
  onCreate: (name: string) => Promise<void> | void;
  options?: string[];
}) {
  const [value, setValue] = useState('Aon Re');
  return (
    <CreatableCombobox
      label="Placing Broker"
      value={value}
      options={options}
      onChange={setValue}
      onCreate={onCreate}
    />
  );
}

describe('directory controls', () => {
  it('keeps underwriter and pricing analyst on a strict select, including a legacy value', () => {
    render(<StrictNameSelect label="Lead Underwriter" value="Legacy Desk" names={['Lead Underwriter', 'UW Team B']} onChange={() => undefined} />);
    const select = screen.getByRole('combobox', { name: 'Lead Underwriter' });
    expect(select.tagName).toBe('SELECT');
    expect(screen.getByRole('option', { name: 'Legacy Desk' })).toBeTruthy();
    expect(screen.getByRole('option', { name: 'UW Team B' })).toBeTruthy();
    expect(screen.queryByRole('textbox', { name: 'Lead Underwriter' })).toBeNull();
  });

  it('shows a legacy credit rating and the standard list', () => {
    render(<CreditRatingSelect value="House Grade" onChange={() => undefined} />);
    expect(screen.getByRole('option', { name: 'House Grade' })).toBeTruthy();
    expect(screen.getByRole('option', { name: 'AM Best A++' })).toBeTruthy();
    expect(screen.getByRole('option', { name: 'S&P AA-' })).toBeTruthy();
    expect(screen.getByRole('option', { name: 'Collateralized' })).toBeTruthy();
    expect(screen.getByRole('option', { name: 'Unrated' })).toBeTruthy();
  });

  it('saves a new broker company from the combobox and does not save an unchanged value', async () => {
    const onCreate = vi.fn(async () => undefined);
    render(<BrokerField onCreate={onCreate} />);
    const input = screen.getByRole('combobox', { name: 'Placing Broker' });
    fireEvent.focus(input);
    fireEvent.blur(input);
    expect(onCreate).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: 'Harbour Re' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onCreate).toHaveBeenCalledWith('Harbour Re');
  });

  it('prioritizes broker contacts for the placing broker and shows all when none match', () => {
    const companies = [
      { id: 'br-aon', name: 'Aon Re' },
      { id: 'br-guy', name: 'Guy Carpenter' },
    ];
    const contacts = [
      { id: 'ct-1', name: 'Ada', companyId: 'br-aon', email: null, phone: null },
      { id: 'ct-2', name: 'Ben', companyId: null, email: null, phone: null },
    ];
    expect(contactsForPlacingBroker(contacts, companies, 'Aon Re').map((row) => row.name)).toEqual(['Ada']);
    expect(contactsForPlacingBroker(contacts, companies, 'Guy Carpenter').map((row) => row.name)).toEqual(['Ada', 'Ben']);
    expect(contactsForPlacingBroker(contacts, companies, '').map((row) => row.name)).toEqual(['Ada', 'Ben']);
  });
});
