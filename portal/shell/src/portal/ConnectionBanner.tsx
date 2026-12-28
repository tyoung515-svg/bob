import { portalMessage } from './portal-protocol';
import { useEffect, useRef } from 'react';
import type { ConnectionBannerProps } from './desktop-props';
import { isTransportFault } from './portal-protocol';
import { RecoveryActions } from './RecoveryActions';
import { modelRestarting } from './model-reload';

export function ConnectionBanner({
  fault, restarting, setView, reconnectAndInspect, busyLabel, linkDown, windowError, invoke
}: ConnectionBannerProps) {
  const retry = useRef(reconnectAndInspect);
  retry.current = reconnectAndInspect;
  const reason = linkDown ? windowError ?? fault : fault;
  const refused = !!reason && !isTransportFault(reason);
  const waiting = modelRestarting(invoke);
  useEffect(() => {
    if (refused || !linkDown || busyLabel || waiting) return;
    // Reopen the connection and inspect saved history only. Never replay a send.
    const timer = window.setTimeout(() => void retry.current(), 15000);
    return () => window.clearTimeout(timer);
  }, [linkDown,busyLabel,waiting,refused]);
  if (!fault && (!linkDown || waiting)) return null;

  return <div role="alert" className="portal-fault banner window-notice window-fault-notice connection-banner" data-testid="link-down">
    <span>{refused ? <>{portalMessage(reason)} {portalMessage(reason.hint, '')} <button type="button" onClick={() => setView('settings')}>Open Settings</button></> : linkDown ? "Can't reach Bob. We'll keep trying." : "We couldn't confirm whether your message arrived."}</span>
    {fault?.sent && linkDown && <span>We’ll check your message before you send again.</span>}
    <button type="button" data-testid="link-reconnect" onClick={() => void reconnectAndInspect()} disabled={!!busyLabel}>Retry</button>
    <details><summary>Details</summary>
      {restarting && <p>{restarting}</p>}
      {reason && <p>{portalMessage(reason)} {portalMessage(reason.hint, '')}</p>}
      {fault?.request_id && <p>Message reference {fault.request_id}</p>}
      {fault?.text && <p>Unconfirmed text: <q>{fault.text}</q></p>}
      {fault?.sent && <p>Nothing will be sent again automatically. We’ll check the saved conversation first.</p>}
      <RecoveryActions invoke={invoke} onSettings={() => setView('settings')} />
    </details>
  </div>;
}
