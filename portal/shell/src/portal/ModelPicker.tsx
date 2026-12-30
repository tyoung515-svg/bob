import type { ReactNode } from 'react';
import type { Catalog, ConversationPreferences, ModelEntry } from './portal-protocol';
import { pinRefusal, type ChatPin } from './portal-state';
import { readableModel } from './model-names';

export function providerName(row: ModelEntry): string {
  if (row.provider_label) return row.provider_label;
  const suffix = row.model ? ' / ' + row.model : '';
  return (suffix && row.label?.endsWith(suffix) ? row.label.slice(0, -suffix.length) : row.label) || row.backend || row.id;
}

/** Missing choices means an older server; an explicitly empty list stays empty. */
export function modelChoices(row: ModelEntry) {
  return (row.choices ?? (row.model ? [{ model: row.model, label: row.model, default: true }] : []))
    .filter(choice => typeof choice.model === 'string' && choice.model.trim().length > 0)
    .map(choice => ({ ...choice, label: readableModel(choice.label || choice.model) }));
}

function defaultPick(row: ModelEntry): ChatPin | null {
  if (pinRefusal(row)) return null;
  const choice = modelChoices(row).find(choice => choice.default);
  return choice ? { backend: row.backend, model: choice.model } : null;
}

export function modelName(pin: ChatPin, catalog: Catalog | null): string {
  const rows = catalog?.models.filter(row => row.backend === pin.backend) ?? [];
  const row = rows.find(row => modelChoices(row).some(choice => choice.model === pin.model)) ?? rows[0];
  const choice = row && modelChoices(row).find(choice => choice.model === pin.model);
  return (row ? providerName(row) : pin.backend) + ' / ' + (choice?.label || readableModel(pin.model));
}

export function ModelPicker({id, catalog, pin, defaultName, defaultModel, disabled, onChange, onRefresh, compact = false, children}: {
  id: string; catalog: Catalog | null; pin: ChatPin | null; defaultName: string | null; defaultModel?: string | null;
  disabled: boolean; onChange: (pin: ChatPin | null) => void; compact?: boolean; onRefresh?: () => void;
  children?: ReactNode;
}) {
  const rows = catalog?.models ?? [];
  const row = pin ? rows.find(row => row.backend === pin.backend) : undefined;
  const choices = row ? modelChoices(row) : [];
  const offered = choices.some(choice => choice.model === pin?.model);
  const modelId = id + '-choice';
  return <div className={'provider-model-picker' + (compact ? ' chat-model-picker' : '')}>
    <div className="provider-model-controls">
      <label htmlFor={id}>
        <span>Provider</span>
        <select id={id} data-testid={compact ? 'model-routing-entry' : undefined} aria-label="Provider" value={pin?.backend ?? ''} disabled={disabled}
          onChange={e => {
            if (disabled) return;
            if (!e.target.value) { onChange(null); return; }
            const selected = rows.find(row => row.backend === e.target.value);
            const pick = selected?.available ? defaultPick(selected) : null;
            if (pick) onChange(pick);
          }}>
          <option value="">{!rows.length && catalog && !catalog.backends.length ? 'No model set up' : 'Default · ' + (defaultName ?? 'Default model')}</option>
          {pin && !row && <option value={pin.backend} disabled>{pin.backend} · not offered now</option>}
          {rows.map((row, index) => {
            const reason = !row.available ? row.reason ?? 'not available right now' : pinRefusal(row) ?? (!defaultPick(row) ? 'no default model offered' : null);
            return <option key={row.backend + ':' + index} value={row.backend || 'unavailable:' + index} disabled={!!reason}>
              {providerName(row)}{reason ? ' · unavailable: ' + reason.replaceAll('_', ' ') : ''}
            </option>;
          })}
        </select>
      </label>
      <label htmlFor={modelId}>
        <span>Model for next turn</span>
        {!pin ? <output id={modelId} aria-label="Model for next turn" title={defaultModel ?? undefined}>{defaultModel ? readableModel(defaultModel) : 'Default model'}</output> :
          <select id={modelId} aria-label="Model for next turn" value={pin.model} disabled={disabled || !row?.available || !!pinRefusal(row) || choices.length <= 1 && offered}
            onChange={e => {
              if (disabled || !row?.available || pinRefusal(row)) return;
              const choice = choices.find(choice => choice.model === e.target.value);
              if (choice) onChange({ backend: row.backend, model: choice.model });
            }}>
            {!offered && <option value={pin.model} disabled>{readableModel(pin.model)} · not offered now</option>}
            {choices.map(choice => <option key={choice.model} value={choice.model}>{choice.label}{choice.default ? ' · default' : ''}</option>)}
          </select>}
      </label>
      {children}
    </div>
    {onRefresh && <button type="button" className="refresh-icon" title="Refresh models" aria-label="Refresh models" onClick={onRefresh}><span className="sr-only">Refresh models</span></button>}
  </div>;
}

export function choiceName(prefs: ConversationPreferences, item: {name?:string|null;label:string}) {
  return readableModel(item.name && prefs.choices.filter(choice => choice.name === item.name).length <= 1 ? item.name : item.label);
}

export function ConversationModelPicker({ id, shared, preferences, disabled, onChange, onRefresh, compact = false, children }: {
  id: string; shared?: boolean; preferences: ConversationPreferences | null; disabled: boolean;
  onChange: (pin: ChatPin | null) => void; onRefresh: () => void; compact?: boolean; children?: ReactNode;
}) {
  const effective = preferences?.effective;
  const effectiveName = readableModel(effective?.label ?? '');
  const choices = preferences?.choices ?? [];
  const value = (backend: string | null, model: string | null) => JSON.stringify([backend, model]);
  const current = effective?.source === 'conversation' ? value(effective.backend, effective.model) : '';
  const offered = choices.some(choice => value(choice.backend, choice.model) === current);
  if (shared && preferences && effective) {
    const automatic = preferences.automatic;
    const automaticName = automatic && choiceName(preferences, automatic);
    return <div className="chat-choices">
      <strong>For this chat, from the next reply</strong>
      <div role="group" aria-label="Model" id={id}>
        <button type="button" disabled={disabled} aria-pressed={!current} onClick={() => onChange(null)}>
          Automatic{automaticName && <small>{automaticName}</small>}
        </button>
        {current && !offered && <button type="button" disabled aria-pressed="true">
          {choiceName(preferences,effective)}<small>{effective.reason ?? 'No longer offered'}</small>
        </button>}
        {choices.map(choice => {
          const key = value(choice.backend, choice.model);
          const where = choice.where === 'home' ? 'At home' : choice.where === 'online' ? 'Online' : '';
          const hint = [where, choice.reason || (!choice.available && 'Unavailable')].filter(Boolean).join(' · ');
          return <button type="button" key={key} disabled={disabled || !choice.available} aria-pressed={current === key}
            onClick={() => onChange({backend:choice.backend,model:choice.model})}>
            {choiceName(preferences,choice)}{hint && <small>{hint}</small>}
          </button>;
        })}
      </div>
      {children}
      <button type="button" onClick={onRefresh}>Refresh models</button>
    </div>;
  }
  return <div className={'provider-model-picker' + (compact ? ' chat-model-picker' : '')}>
    <div className="provider-model-controls conversation-model-controls">
      <label htmlFor={id}>
        <span>Model</span>
        <select id={id} data-testid={compact ? 'model-routing-entry' : undefined} value={current}
          disabled={disabled || !preferences} title={effective?.reason ?? effectiveName}
          onChange={event => {
            if (!event.currentTarget.value) { onChange(null); return; }
            const choice = choices.find(choice => choice.available && value(choice.backend, choice.model) === event.currentTarget.value);
            if (choice) onChange({ backend: choice.backend, model: choice.model });
          }}>
          <option value="">{!effective ? 'Conversation model' : current ? 'Use default' : effectiveName + ' · default'}</option>
          {current && !offered && <option value={current} disabled>{effectiveName} · {effective?.reason ?? 'no longer offered'}</option>}
          {choices.map(choice => {
            const key = value(choice.backend, choice.model);
            return <option key={key} value={key} disabled={!choice.available}>
              {key === current ? effectiveName : readableModel(choice.label)}{!choice.available ? ' · unavailable: ' + (choice.reason ?? 'provider unavailable') : ''}
            </option>;
          })}
        </select>
      </label>
      {children}
    </div>
    <button type="button" className="refresh-icon" title="Refresh models" aria-label="Refresh models" onClick={onRefresh}><span className="sr-only">Refresh models</span></button>
  </div>;
}
