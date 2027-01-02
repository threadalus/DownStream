import { StrictMode } from 'react';
import { AppRuntimeProvider, SessionGate } from './app/index';
import { createAppRouter } from './router/index';

export { createAppRouter };

export function App() {
  return (
    <StrictMode>
      <AppRuntimeProvider>
        <SessionGate createRouter={(runtime) => createAppRouter({ runtime })} />
      </AppRuntimeProvider>
    </StrictMode>
  );
}
