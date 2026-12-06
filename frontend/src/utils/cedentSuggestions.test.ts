import { describe, expect, it } from 'vitest';
import { cedentNameSuggestions } from './cedentSuggestions';

describe('cedentNameSuggestions', () => {
  const stored = ['Farmers Group', 'ILW Market Protection', 'Farmers Group', 'Apex Mutual', 'apex mutual'];

  it('suggests the exact stored spelling for a typed prefix', () => {
    expect(cedentNameSuggestions(stored, 'farm')).toEqual(['Farmers Group']);
    expect(cedentNameSuggestions(stored, '  ILW')).toEqual(['ILW Market Protection']);
  });

  it('keeps a different spelling as its own cedent', () => {
    expect(cedentNameSuggestions(stored, 'apex')).toEqual(['Apex Mutual', 'apex mutual']);
    expect(cedentNameSuggestions(stored, 'Farmers Groupe')).toEqual([]);
    expect(cedentNameSuggestions(stored, 'mers')).toEqual([]);
  });

  it('does not offer the string already in the field', () => {
    expect(cedentNameSuggestions(stored, 'Farmers Group')).toEqual([]);
    expect(cedentNameSuggestions(stored, 'farmers group')).toEqual(['Farmers Group']);
  });

  it('offers nothing until the user types', () => {
    expect(cedentNameSuggestions(stored, '')).toEqual([]);
    expect(cedentNameSuggestions(stored, '   ')).toEqual([]);
  });

  it('lists each stored string once', () => {
    expect(cedentNameSuggestions(['Harborline Mutual', 'Harborline Mutual'], 'Har')).toEqual(['Harborline Mutual']);
  });
});
