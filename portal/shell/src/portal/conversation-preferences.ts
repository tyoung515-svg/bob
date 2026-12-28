import { useCallback, useEffect, useRef, useState } from 'react';
import type { PortalClient } from './portal-client';
import { isTransportFault, supportsOperation, toPortalError, type ConversationPreferences, type ConversationPreferencesPatch, type Hello } from './portal-protocol';

export function supportsConversationPreferences(hello: Hello | null): boolean {
  return ['conversations.preferences.get', 'conversations.preferences.update'].every(name => supportsOperation(hello, name, 1));
}

const changedLine = 'Changed elsewhere; showing the current setting.';

export function useConversationPreferences(client: PortalClient, id: string | undefined, faceId: string | undefined, scope: string) {
  const [loaded, setLoaded] = useState<{ scope: string; value: ConversationPreferences } | null>(null);
  const [status, setStatus] = useState({ scope, line: '' });
  const [reading, setReading] = useState(false);
  const [saving, setSaving] = useState(false);
  const sequence = useRef(0);
  const writing = useRef<string | undefined>(undefined);
  const refreshPending = useRef(false);

  const read = useCallback(async (line = ''): Promise<void> => {
    if (!id || current.current.id !== id || current.current.scope !== scope) return;
    if (writing.current === id) {
      refreshPending.current = true;
      return;
    }
    const request = ++sequence.current;
    setReading(true);
    try {
      const next = await client.conversationPreferences(id, faceId);
      if (request !== sequence.current) return;
      setLoaded({ scope, value: next });
      setStatus({ scope, line });
    } catch (error) {
      if (request !== sequence.current) return;
      const failure = toPortalError(error);
      setStatus({ scope, line: isTransportFault(failure) ? 'Could not read conversation settings. Check the connection to Bob.'
        : ['Could not read conversation settings.', failure.detail].filter(Boolean).join(' ') });
    } finally {
      if (request === sequence.current) setReading(false);
    }
  }, [client, id, faceId, scope]);
  const current = useRef({ id, scope, read });
  current.current = { id, scope, read };

  useEffect(() => {
    const focus = () => void read();
    focus();
    if (id) {
      window.addEventListener('focus', focus);
      window.addEventListener('bob-model-changed', focus);
    }
    return () => {
      ++sequence.current;
      window.removeEventListener('focus', focus);
      window.removeEventListener('bob-model-changed', focus);
    };
  }, [id, read]);

  const preferences = loaded?.scope === scope ? loaded.value : null;
  async function change(patch: ConversationPreferencesPatch) {
    if (!id || !preferences || reading || writing.current) return;
    const setting = 'model' in patch ? 'model' : 'effort';
    const request = ++sequence.current;
    writing.current = id;
    refreshPending.current = false;
    setSaving(true);
    setStatus({ scope, line: '' });
    let conflict = false;
    let failureLine = '';
    try {
      const value = await client.updateConversationPreferences(id, patch, faceId);
      if (request === sequence.current) setLoaded({ scope, value });
    } catch (error) {
      const failure = toPortalError(error);
      conflict = failure.code === 'preferences_changed';
      if (!conflict && request === sequence.current) {
        failureLine = isTransportFault(failure) ? `Could not confirm the ${setting} change. Check the connection to Bob.`
          : [`Could not change ${setting}.`, failure.detail || (failure.code === 'invalid_pin' ? 'That model is no longer available.' : '')].filter(Boolean).join(' ');
        setStatus({ scope, line: failureLine });
      }
    } finally {
      writing.current = undefined;
      setSaving(false);
      if (current.current.id === id && (conflict || refreshPending.current || request !== sequence.current)) {
        void current.current.read(conflict ? changedLine : failureLine);
      }
    }
  }

  return { preferences, line: status.scope === scope ? status.line : '', busy: reading || saving,
    isSaving: (conversationId: string) => writing.current === conversationId, read, change,
    refresh: (conversationId: string) => {
      if (current.current.id === conversationId) return current.current.read();
    } };
}
