import { QueryClientProvider } from '@tanstack/react-query';
import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { PasswordGate } from './components/PasswordGate';
import { MarketingHome } from './marketing/MarketingHome';
import { isMarketingLocation } from './marketing/location';
import { BookQueryClient } from './utils/bookQueryClient';
import './index.css';

const queryClient = new BookQueryClient({
  defaultOptions: {
    queries: {
      // Mutations explicitly invalidate affected query keys; never re-run heavy
      // Modal / Rust calculations just because the user switched tabs or windows.
      refetchOnWindowFocus: false,
      staleTime: 5 * 60 * 1000,
    },
  },
});

function Root() {
  const [marketing, setMarketing] = useState(() => isMarketingLocation(window.location));

  useEffect(() => {
    const sync = () => setMarketing(isMarketingLocation(window.location));
    window.addEventListener('popstate', sync);
    window.addEventListener('hashchange', sync);
    return () => {
      window.removeEventListener('popstate', sync);
      window.removeEventListener('hashchange', sync);
    };
  }, []);

  if (marketing) return <MarketingHome />;

  return (
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  );
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <PasswordGate>
      <Root />
    </PasswordGate>
  </React.StrictMode>,
);
