import type { ConversationPreferences } from './portal-protocol';

const labels = new Map([['low', 'Low'], ['medium', 'Medium'], ['high', 'High'], ['xhigh', 'Extra high'], ['max', 'Max'], ['ultra', 'Ultra']]);

export function EffortPicker({ shared, effort, disabled, onChange }: {
  shared?: boolean; effort?: ConversationPreferences['effort']; disabled: boolean; onChange: (effort: string | null) => void;
}) {
  if (!effort?.choices.length) return null;
  return <label className="effort-picker" htmlFor="portal-chat-effort">
    <span>Effort</span>
    <select id="portal-chat-effort" value={effort.value ?? ''} disabled={disabled}
      onChange={event => {
        const value = event.currentTarget.value;
        if (!value || effort.choices.includes(value)) onChange(value || null);
      }}>
      <option value="">{shared ? 'Normal' : 'Default'}</option>
      {effort.choices.map(choice => <option key={choice} value={choice}>{labels.get(choice) ?? choice}</option>)}
    </select>
  </label>;
}
