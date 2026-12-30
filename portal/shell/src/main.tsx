import React from 'react';
import { invoke } from '@tauri-apps/api/core';
import { getCurrentWindow } from '@tauri-apps/api/window';
import ReactDOM from 'react-dom/client';
import { PageAlone } from './portal/PageWindow';
import { PortalShell as Shell } from './portal/PortalShell';
import { toPortalError } from './portal/portal-protocol';
import './styles.css';
import './workbench.css';
import { looks, startLook } from './portal/look/store';

startLook();

// WebKitGTK opens the list of a drop-down in a window of the system. Give that one the look as well.
if (/Linux/.test(navigator.userAgent) && !/Chrom/.test(navigator.userAgent)) {
  let sent = '';
  const colors = () => {
    const { field, ink, actionTint: chosen, outline: line } = looks.get().palette, key = [field, ink, chosen, line].join();
    if (key === sent) return;
    sent = key;
    void invoke('menu_colors', { field, ink, chosen, line }).catch(() => undefined); // The list stays readable without it.
  };
  looks.subscribe(colors);
  colors();
}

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
// A window that one page has for itself may ask for that page and nothing else.
function pageWindow() { try { return getCurrentWindow().label.startsWith('page-'); } catch { return false; } }
if (pageWindow()) root.render(<PageAlone invoke={invoke} />);
else invoke<boolean>('app_developer_mode')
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
