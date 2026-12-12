import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React, { useEffect, useState } from 'react';
import ReactDOM from 'react-dom/client';
import { App } from './App';
import { MarketingHome } from './marketing/MarketingHome';
import { isMarketingLocation } from './marketing/location';
import './index.css';

const queryClient = new QueryClient();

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
    <Root />
  </React.StrictMode>,
);
