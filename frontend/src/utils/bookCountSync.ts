import { useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import type { HealthStatus } from '../types/contracts';

interface Answer<T> {
  data?: T;
  dataUpdatedAt: number;
  isFetching: boolean;
}

/**
 * Keeps the deal lists in step with the server when deals come or go outside this tab.
 *
 * The server's count is read every 30 seconds, so right after a new deal or a renewal it is the
 * count that is old, not the lists: then only the count is read again. Each difference is acted on
 * once. A list that is already marked waits for its page to open.
 */
export function useBookCountSync(programmes: Answer<readonly unknown[]>, health: Answer<HealthStatus>): void {
  const qc = useQueryClient();
  const handled = useRef('');
  const listed = programmes.data?.length;
  const onServer = health.data?.programmesLoaded;

  useEffect(() => {
    if (listed === undefined || programmes.isFetching || health.isFetching) return;
    const contracts = qc.getQueryData<unknown[]>(['contracts']);
    const contractsOff = (count: number) =>
      Array.isArray(contracts) && contracts.length !== count && !qc.getQueryState(['contracts'])?.isInvalidated;
    const once = (difference: string, keys: string[]) => {
      if (handled.current === difference) return;
      handled.current = difference;
      Promise.all(keys.map((key) => qc.invalidateQueries({ queryKey: [key] }))).catch(() => {
        // Never permanently latch `handled` if a transient network error occurred (`H-15.3`).
        if (handled.current === difference) handled.current = '';
      });
    };

    if (typeof onServer === 'number' && listed !== onServer) {
      if (health.dataUpdatedAt < programmes.dataUpdatedAt) once(`count ${health.dataUpdatedAt}`, ['health']);
      else once(`lists ${listed} of ${onServer}`, ['programmes', 'contracts']);
    } else if (contractsOff(listed)) {
      once(`contracts ${contracts?.length} of ${listed}`, ['contracts']);
    } else {
      handled.current = '';
    }
  }, [qc, listed, onServer, programmes.isFetching, programmes.dataUpdatedAt, health.isFetching, health.dataUpdatedAt]);
}
