import { portalMessage } from './portal-protocol';
import { createContext, useContext } from 'react';

import { isTransportFault, type PortalError } from './portal-protocol';
export const ConnectionDown = createContext(false);
export function ListState({loading,failed,retry,children}: {
  loading?:boolean; failed?:PortalError | null; retry?:()=>void; children:React.ReactNode;
}) {
  // While disconnected the stage banner owns the only diagnosis and retry.
  if (useContext(ConnectionDown)) return null;
  if (failed) return <p role="alert">{isTransportFault(failed) ? "Can't reach Bob." : portalMessage(failed)} <button type="button" onClick={retry}>Retry</button></p>;
  return <p role="status" className="subtle list-state">{loading ? 'Loading…' : children}</p>;
}
