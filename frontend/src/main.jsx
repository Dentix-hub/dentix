import React, { StrictMode } from 'react';
import logger from '@/utils/logger';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
// Sentry Removed - Replaced by Internal Logger
import App from './App.jsx';
import './index.css';
import './i18n'; // Initialize i18n
import { deleteLegacyImageCache } from './pwa/legacyCacheCleanup';
import { installPreloadRecovery } from './pwa/preloadRecovery';

installPreloadRecovery();

class DiagnosticErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, info) {
    logger.error('🔴 [DENTIX DIAGNOSTIC] Error:', error.message);
    logger.error('🔴 [DENTIX DIAGNOSTIC] Component Stack:', info.componentStack);
    logger.error('🔴 [DENTIX DIAGNOSTIC] Full Error:', error);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div style={{ padding: 20, fontFamily: 'monospace', color: 'red' }}>
          <h2>React Error #130 — Component Diagnostic</h2>
          <p>{this.state.error?.message}</p>
          <p style={{ fontSize: 12 }}>Check browser console for componentStack</p>
        </div>
      );
    }
    return this.props.children;
  }
}

async function renderApplication() {
  const container = document.getElementById('root');
  if (!container) return;
  const root = createRoot(container);

  root.render(
    <StrictMode>
      <DiagnosticErrorBoundary>
        <BrowserRouter>
          <App />
        </BrowserRouter>
      </DiagnosticErrorBoundary>
    </StrictMode>
  );

  // Non-blocking background cleanup: never delay first paint for cache eviction.
  void deleteLegacyImageCache().catch(() => {});
}

void renderApplication();
