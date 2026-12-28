import React from 'react';
import { invoke } from '@tauri-apps/api/core';
import ReactDOM from 'react-dom/client';
import { PortalShell as Shell } from './portal/PortalShell';
import { toPortalError } from './portal/portal-protocol';
import './styles.css';
import './workbench.css';
import { startLook } from './portal/look/store';

startLook();

// The web view opens a dropped file or link in place of the program. Only text fields and
// parts that handle a drop themselves may take one.
for (const type of ['dragover', 'drop'] as const) window.addEventListener(type, (event) => {
  const types = event.dataTransfer?.types ?? [];
  if (event.defaultPrevented || !(types.includes('Files') || types.includes('text/uri-list'))) return;
  if (!types.includes('Files') && (event.target as Element | null)?.closest?.('input,textarea')) return;
  event.preventDefault();
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'none';
});

// FunctionalApp / WorkbenchApp is available only through a developer-enabled profile.
const root = ReactDOM.createRoot(document.getElementById('root') as HTMLElement);
invoke<boolean>('app_developer_mode')
  .then(() => {
    root.render(<React.StrictMode><Shell invoke={invoke} /></React.StrictMode>);
  })
  .catch((error) => {
    // Developer-mode detection failing must not hide the product surface.
    console.warn('developer-mode detection failed', toPortalError(error).detail);
    root.render(
      <React.StrictMode>
        <Shell invoke={invoke} />
      </React.StrictMode>,
    );
  });
