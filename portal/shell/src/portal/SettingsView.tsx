import { Protected } from './look/Protected';
import { Avatar } from './AgentList';
import { Fragment, useEffect, useState, type ReactNode } from 'react';
import { anyYoloSkipped, resetYoloSkips } from './yolo-skip';
import { ExecutionApprovals } from './ExecutionApprovals';
import { humanOwner, operationReason, ownerEligible } from './durable-runs';
import { ModelSetup } from './ModelSetup';
import { AgentModels } from './AgentModels';
import { EmbedderSetup } from './EmbedderSetup';
import { LinkedBobServer } from './LinkedBobServer';
import { Phones, offline, olderBob, ownerOnly } from './Phones';
import { PhoneCard } from './PhoneCard';
import { PcPhoneApprovals } from './PcAccess';
import { PcLinkSettings } from './PcLink';
import { SelfRepair } from './SelfRepair';
import { PasswordChange } from './PasswordChange';
import { FactorRecovery, recoveryOwner } from './FactorRecovery';
import { ApprovalPolicyEditor, ProviderKeys } from './SettingsControls';
import { pinLabel } from './portal-state';
import type { NativeInvoke } from '../workbench/workbench-client';
import type { PortalClient } from './portal-client';
import { portalMessage, replacedProblems, supportsOperation, toPortalError, txt } from './portal-protocol';
import type { BuilderModeSet, Catalog, Hello, ProfilesPayload } from './portal-protocol';
import { useOwnerAction } from './OwnerControls';

import { AppearancePane } from './look/AppearancePane';
import { useLook } from './look/store';
export { oldDefaults as DEFAULT_APPEARANCE } from './look/tokens';

type Pane = 'this_pc' | 'security' | 'appearance' | 'account' | 'keys' | 'models' | 'connections' | 'phones' | 'approvals' | 'data';

const PANES: { id: Pane; label: string }[] = [
  { id: 'appearance', label: 'Appearance' },
  { id: 'account', label: 'Account & sign-in' },
  { id: 'security', label: 'Security' },
  { id: 'keys', label: 'Keys & sign-ins' },
  { id: 'models', label: 'Models' },
  { id: 'connections', label: 'Connection' },
  { id: 'phones', label: 'Phones' },
  { id: 'this_pc', label: 'This PC' },
  { id: 'approvals', label: 'Approvals & scope' },
  { id: 'data', label: 'Data on this PC' },
];

type LocalAuth = { name: string; how: string; present: boolean; modified: number | null };

const PASSWORD_STEPS = `read -s -P 'New Bob password: ' pw1; echo
read -s -P 'Type it again: ' pw2; echo
if test -z "$pw1"; or test "$pw1" != "$pw2"; or string match -qr '[\\x22\\x27\\x5c]' -- "$pw1"
    echo 'Not changed: empty, mismatched, or contains a quote or backslash.'
else
    umask 077; mkdir -p ~/.config/bobclaw ~/.config/systemd/user/bobclaw-gateway.service.d
    printf 'BOBCLAW_PASSWORD=%s\\n' "$pw1" > ~/.config/bobclaw/bob-gateway-password.env
    printf '[Service]\\nEnvironmentFile=%%h/.config/bobclaw/bob-gateway-password.env\\n' > ~/.config/systemd/user/bobclaw-gateway.service.d/20-bob-password.conf
    systemctl --user daemon-reload; and systemctl --user restart bobclaw-gateway.service
    sleep 3; systemctl --user is-active bobclaw-gateway.service
end
set -e pw1; set -e pw2`;

const ROLLBACK_STEPS = `rm -f ~/.config/systemd/user/bobclaw-gateway.service.d/20-bob-password.conf ~/.config/bobclaw/bob-gateway-password.env
systemctl --user daemon-reload; and systemctl --user restart bobclaw-gateway.service
systemctl --user is-active bobclaw-gateway.service`;

function Copy({ text }: { text: string }) {
  const [state, setState] = useState('Copy');
  return (
    <button
      type="button"
      onClick={() =>
        void navigator.clipboard?.writeText(text).then(
          () => setState('Copied'),
          () => setState('Copy failed'),
        )
      }
    >
      {state}
    </button>
  );
}

type ConnectionValues = { mode: 'server' | 'this_pc'; lane: string; user: string; host: string; broker: string };
export type ConnectionPayload = { [Field in keyof ConnectionValues]: { value: ConnectionValues[Field]; source: 'env' | 'settings' | 'default' } };

export function serverSshHint(connection: ConnectionPayload | null): string | null {
  const user = connection?.user?.value, host = connection?.host?.value;
  return connection?.mode?.value === 'server' && user && host ? `ssh ${user}@${host}` : null;
}
export function ServerSshHint({ connection }: { connection: ConnectionPayload | null }) {
  const command = serverSshHint(connection);
  return command ? <>Open a terminal on this PC and connect: <code>{command}</code>.</>
    : <>Set the SSH user and host in Settings → Connection before connecting in a terminal.</>;
}

/** The effective connection mode a native connection payload reports; null when it carries none. */
export function connectionMode(payload: unknown): ConnectionValues['mode'] | null {
  const value = (payload as { mode?: { value?: unknown } } | null | undefined)?.mode?.value;
  return value === 'this_pc' || value === 'server' ? value : null;
}

/**
 * What Settings → Connection may list for the effective mode. `transport` is the native
 * `portal_profiles` description and can be older than the saved connection (it is read once at
 * startup, before first-run setup picks This PC), so it is used only when it describes `mode`.
 * SSH host, ssh program and server broker path are returned for `server` mode only.
 */
export function connectionFacts(mode: ConnectionValues['mode'] | null, lane: string, transport: ProfilesPayload['transport'] | null | undefined): [string, string, boolean][] {
  if (!mode) return [];
  const local = mode === 'this_pc';
  const described = !!transport && (transport.mode ? transport.mode === mode : (transport.kind === 'ssh_stdio_jsonl') !== local);
  const rows: [string, string, boolean][] = [['mode', local ? 'This PC' : 'A Bob server', false]];
  if (local) {
    rows.push(['lane', lane || (described && transport.lane) || 'not reported', false]);
    rows.push(['runtime transport', described ? transport.kind : 'not reported', false]);
    // In This PC mode the native payload reuses its `ssh` field for the local runtime launcher.
    if (described && transport.ssh) rows.push(['runtime program', transport.ssh, true]);
    return rows;
  }
  if (!described) return [...rows, ['transport', 'not reported', false]];
  return [...rows, ['transport', `${transport.kind} · ${(transport.targets ?? []).join(' → ')}`, false],
    ['ssh', transport.ssh, true], ['broker', transport.broker, true]];
}

export function ServerConnection({ invoke, serverOnly = false, onSaved, onLoaded }: {
  invoke: NativeInvoke; serverOnly?: boolean; onSaved?: (payload: ConnectionPayload) => void; onLoaded?: (payload: ConnectionPayload) => void;
}) {
  const [connection, setConnection] = useState<ConnectionPayload | null>(null);
  const [values, setValues] = useState<ConnectionValues>({ mode: 'server', lane: '', user: '', host: '', broker: '' });
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const [error, setError] = useState('');

  function loaded(payload: ConnectionPayload) {
    setConnection(payload);
    setValues({ mode: serverOnly ? 'server' : payload.mode.value, lane: payload.lane.value,
      user: payload.user.value, host: payload.host.value, broker: payload.broker.value });
    onLoaded?.(payload);
  }

  useEffect(() => {
    let alive = true;
    void invoke<ConnectionPayload>('portal_connection_get').then(
      (payload) => { if (alive) loaded(payload); },
      (reason) => { if (alive) setError(portalMessage(reason)); },
    );
    return () => { alive = false; };
  }, [invoke]);

  async function save() {
    const required = values.mode === 'server' ? [['user', 'SSH user'], ['host', 'server host'], ['broker', 'broker path']] as const : [];
    const missing = required.filter(([field]) => !values[field].trim()).map(([, label]) => label);
    if (missing.length) { setNote(''); setError(`Enter the missing ${missing.join(', ')}. Ask the person who runs the server for these values.`); return; }
    setBusy(true);
    setNote('');
    setError('');
    try {
      const args = values.mode === 'this_pc'
        ? { mode: values.mode, lane: values.lane }
        : { mode: values.mode, user: values.user, host: values.host, broker: values.broker };
      const payload = await invoke<ConnectionPayload>('portal_connection_set', args);
      loaded(payload);
      onSaved?.(payload);
      setNote('Saved. The next request will reconnect using these settings. Environment values take precedence.');
    } catch (reason) {
      setError(portalMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Protected label="Server connection"><section className="set-card" aria-label="Server connection">
      <h3>Server connection</h3>
      {values.mode === 'server' && <p>Ask the person who set up Bob for the username, server address and full path to the connection program.</p>}
      <form className="server-connection" onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <fieldset disabled={busy}>
          <legend>Connect to</legend>
          {(serverOnly ? [['server', 'A Bob server']] as const : [['this_pc', 'This PC'], ['server', 'A Bob server']] as const).map(([mode, label]) => (
            <label key={mode}>
              <input type="radio" name="connection-mode" value={mode} checked={values.mode === mode}
                onChange={() => { setValues({ ...values, mode }); setNote(''); setError(''); }} />
              {label}
            </label>
          ))}
          <small className="subtle">Source: {connection?.mode.source ?? 'unavailable'}</small>
        </fieldset>
        {(values.mode === 'this_pc' ? [['lane', 'Lane']] as const
          : [['user', 'User'], ['host', 'Host'], ['broker', 'Broker path']] as const).map(([field, label]) => (
          <div className="server-connection-field" key={field}>
            <label htmlFor={`connection-${field}`}>{label}</label>
            <input id={`connection-${field}`} value={values[field]} autoComplete="off" spellCheck={false}
              disabled={busy} onChange={(event) => setValues({ ...values, [field]: event.target.value })} />
            <small className="subtle">Source: {connection?.[field].source ?? 'unavailable'}</small>
          </div>
        ))}
        <div className="row-actions"><button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button></div>
      </form>
      {note && <p className="notice" role="status">{note}</p>}
      {error && <p className="caveat" role="alert">{error}</p>}
    </section></Protected>
  );
}

/** Open at first when it is needed. It keeps its place, so nothing typed inside is lost when that changes. */
function Folded({simple,open,title,children}:{simple:boolean; open:boolean; title:string; children:React.ReactNode}) {
  const [start] = useState(open);
  return simple ? <details className="set-advanced" open={start || undefined}><summary>{title}</summary>{children}</details> : <>{children}</>;
}

export function SettingsView({
  desk,
  client,
  invoke,
  hello,
  catalog,
  profiles,
  onProfiles,
  onReconnect,
  onConnectionSaved,
  pendingApprovals,
  onConfigured,
  modelSetupRequest = 0, embedderRequest = 0, pcRequest = 0,
  developerNotes,
}: {
  client: PortalClient;
  invoke: NativeInvoke;
  hello: Hello | null;
  catalog: Catalog | null;
  profiles: ProfilesPayload | null;
  onProfiles: (payload: ProfilesPayload) => void;
  onReconnect: () => void;
  onConnectionSaved?: (payload: ConnectionPayload) => void;
  pendingApprovals: number;
  onConfigured?: () => void | Promise<void>;
  modelSetupRequest?: number; embedderRequest?: number; pcRequest?: number;
  developerNotes?: ReactNode;
  desk?:import('./work-desk').WorkDesk|null;
}) {
  const [pane, setPane] = useState<Pane>('appearance');
  const [auths, setAuths] = useState<LocalAuth[] | null>(null);
  const [profileChoice, setProfileChoice] = useState(profiles?.active ?? 'bob_server');
  const [profileNote, setProfileNote] = useState('');
  // The saved connection as the native layer reports it, and a transport description re-read
  // after it: the `profiles` prop is a startup snapshot and may describe the previous mode.
  const [connection, setConnection] = useState<ConnectionPayload | null>(null);
  useEffect(() => {
    let alive = true;
    void invoke<ConnectionPayload>('portal_connection_get').then(
      (payload) => { if (alive) setConnection(payload); }, () => undefined,
    );
    return () => { alive = false; };
  }, [invoke]);
  const [liveTransport, setLiveTransport] = useState<ProfilesPayload['transport'] | null>(null);
  function connectionLoaded(payload: ConnectionPayload) {
    setConnection(payload);
    void invoke<ProfilesPayload>('portal_profiles').then(
      (fresh) => { if (fresh?.transport && typeof fresh.transport.kind === 'string') setLiveTransport(fresh.transport); },
      () => undefined, // The details below then list only what the connection payload itself carries.
    );
  }
  const transport = liveTransport ?? profiles?.transport;
  const mode = connectionMode(connection) ?? (transport?.mode === 'this_pc' || transport?.mode === 'server' ? transport.mode
    : transport?.kind ? (transport.kind === 'ssh_stdio_jsonl' ? 'server' : 'this_pc') : null);
  const canManageChannels = (humanOwner(hello?.identity) || (hello?.identity.token_type === 'portal' && hello.identity.owner_controls_eligible === true));
  const windows = typeof window !== 'undefined' && /Windows/i.test(window.navigator.userAgent);
  const facts = connectionFacts(mode, connection?.lane?.value ?? '', transport);
  const [now, setNow] = useState(Date.now());
  const { look, online } = useLook();

  useEffect(() => { if (modelSetupRequest || embedderRequest) setPane('models'); }, [modelSetupRequest,embedderRequest]);
  useEffect(() => { if (pcRequest) setPane('this_pc'); }, [pcRequest]);
  useEffect(() => {
    if (pane==='models' && embedderRequest)
      document.querySelector('.embedder-setup')?.scrollIntoView?.({block:'center'});
  },[pane,embedderRequest]);

  useEffect(() => {
    if (pane !== 'keys' || auths) return;
    void invoke<LocalAuth[]>('local_auth_status')
      .then(setAuths)
      .catch(() => setAuths([]));
  }, [pane, auths, invoke]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  const passwordReason = operationReason(catalog, 'auth.change_password');

  const expires = hello ? Date.parse(hello.identity.expires_at) : NaN;
  const minutesLeft = Number.isFinite(expires) ? Math.round((expires - now) / 60000) : null;

  async function applyProfile() {
    try {
      const payload = await client.selectProfile(profileChoice);
      onProfiles(payload);
      setProfileNote(`Runtime profile is now ${payload.active}.`);
    } catch (e) {
      setProfileNote(portalMessage(e));
    }
  }

  function experts(content:React.ReactNode) {
    return look.detail==='simple' ? <details className="set-advanced" key={pane}><summary>For experts</summary>{content}</details> : content;
  }
  function panel() {
    switch (pane) {
      case 'appearance': return <><AppearancePane faces={catalog?.faces} />
        {desk?.has('calendar.list') && <section className="set-card"><h3>Calendar</h3>
          <label className="look-check"><input type="checkbox" checked={desk.alerts} onChange={()=>desk.toggleAlerts()}/>Calendar reminders on this PC</label></section>}</>;
      case 'security':
        return recoveryOwner(hello?.identity) ? <FactorRecovery key={JSON.stringify([hello?.identity.gateway, hello?.identity.sub])} client={client} catalog={catalog} onReconnect={onReconnect} /> : null;
      case 'account':
        return (
          <>
            <section className="set-card">
              <h3>{hello ? 'Signed in' : 'Not connected'}</h3>
              {experts(<dl className="facts">
                <dt>identity</dt>
                <dd>{hello ? txt(hello.identity.sub) : 'not connected'}</dd>
                <dt>gateway</dt>
                <dd>{hello ? txt(hello.identity.gateway) : '—'}</dd>
                <dt>access token</dt>
                <dd>
                  {minutesLeft === null
                    ? 'expiry not reported'
                    : minutesLeft <= 0
                      ? 'expired — reconnect'
                      : `expires in ${minutesLeft >= 120 ? `${Math.round(minutesLeft / 60)} h` : `${minutesLeft} min`}`}
                </dd>
                <dt>how</dt>
                <dd>This app reaches Bob over your SSH key; the broker on the server holds Bob&apos;s scoped token. The app never sees or stores it.</dd>
              </dl>)}
              <button type="button" onClick={onReconnect}>
                Reconnect
              </button>
            </section>
            {hello?.identity.token_type === 'portal' && hello.identity.owner_controls_eligible === true && (
              passwordReason ? experts(<section className="set-card" aria-label="Change Bob password in a terminal">
                <h3>Bob sign-in: password and two-factor</h3>
                <p role="status">{passwordReason}</p>
              <p className="caveat">
                Changing it restarts your Bob gateway, which ends open chat streams. Resetting two-factor is not covered here yet.
              </p>
              <details className="set-advanced" open>
                <summary>Advanced: change it in a terminal instead</summary>
                <ol className="set-steps">
                  <li>
                    <ServerSshHint connection={connection} />
                  </li>
                  <li>
                    Paste these lines. They ask for the new password twice at a hidden prompt, refuse an empty or mismatched one, write it to a
                    file only your user can read, point your gateway at it, restart it and print <code>active</code>.
                    <div className="set-code">
                      <pre>{PASSWORD_STEPS}</pre>
                      <Copy text={PASSWORD_STEPS} />
                    </div>
                  </li>
                  <li>
                    Sign in to Bob with the new password and your two-factor code. Only your gateway reads this file; other lanes keep
                    their own shared setting.
                  </li>
                </ol>
                <details>
                  <summary>If it does not come back up: undo</summary>
                  <div className="set-code">
                    <pre>{ROLLBACK_STEPS}</pre>
                    <Copy text={ROLLBACK_STEPS} />
                  </div>
                  <p className="subtle">This returns the gateway to the shared password it used before.</p>
                </details>
              </details>
              </section>) : <PasswordChange key={JSON.stringify([hello.identity.gateway, hello.identity.sub])} client={client} catalog={catalog} scope={JSON.stringify([hello.identity.gateway, hello.identity.sub])} />
            )}
          </>
        );
      case 'keys':
        return (
          <>
            <ModelSetup invoke={invoke} catalog={catalog} onConfigured={onConfigured} signinOnly />
            {experts(<>
            <ProviderKeys invoke={mode === 'this_pc' ? invoke : undefined} key={JSON.stringify([hello?.identity.gateway, hello?.identity.sub])} client={client} catalog={catalog} owner={ownerEligible(hello?.identity, catalog)} scope={JSON.stringify([hello?.identity.gateway, hello?.identity.sub])} />
            <section className="set-card">
              <h3>{windows ? 'Windows command-line' : 'Command-line'} tool sign-ins</h3>
              <p className="subtle">These show only whether command-line tools have sign-in files on this PC. Bob’s runtime does not use these sign-ins. Checked by file presence only; the files are never opened.</p>
              <ul className="auth-list">
                {(auths ?? []).map((row) => (
                  <li key={row.name}>
                    <span className={`chip ${row.present ? 'ok' : 'off'}`}>{row.present ? 'sign-in file found' : 'not found'}</span>
                    <strong>{row.name}</strong>
                    {row.modified && <small> · updated {new Date(row.modified * 1000).toISOString().slice(0, 10)}</small>}
                    <small className="how">Manage: {row.how}</small>
                  </li>
                ))}
                {auths === null && <li className="subtle">Checking…</li>}
              </ul>
            </section>
            </>)}
          </>
        );
      case 'models':
        return (
          <>
            <Folded simple={look.detail==='simple'} open={!catalog?.models.length || !!modelSetupRequest} title="Add or change a model service">
              <ModelSetup invoke={invoke} catalog={catalog} onConfigured={onConfigured} />
            </Folded>
            <AgentModels client={client} catalog={catalog} hello={hello} key={JSON.stringify([mode, connection?.lane?.value, hello?.identity.gateway, hello?.identity.sub])} />
            {/* Technical, so folded in the simple view, unless the person asked for exactly this card. */}
            {embedderRequest > 0 && <EmbedderSetup invoke={invoke} />}
            {experts(<>
            {!embedderRequest && <EmbedderSetup invoke={invoke} />}
            <section className="set-card">
              <h3>Available agents</h3>
              <p className="subtle">The live registry — read-only.</p>
              <ul className="auth-list">
                {(catalog?.faces ?? []).map((face) => (
                  <li key={face.id}>
                    <span className={`chip ${face.allowed === false ? 'off' : 'ok'}`}>{face.allowed === false ? 'not for this token' : 'usable'}</span>
                    <Avatar agent={{key:face.id,name:face.name}} size={30}/> <strong>{face.name}</strong> <small>{face.id}</small>
                  </li>
                ))}
              </ul>
            </section>
            <section className="set-card">
              <h3>Models</h3>
              {catalog && !catalog.models.length && !catalog.backends.length && <p>No models set up yet <button onClick={() => document.querySelector<HTMLElement>('.model-setup button')?.focus()}>Add a provider</button></p>}
              {!catalog && <p>The model catalog is not loaded.</p>}
              <ul className="auth-list">
                {(catalog?.models ?? []).map((model) => (
                  <li key={model.id}>
                    <span className={`chip ${model.available ? 'ok' : 'off'}`}>{model.available ? 'Ready' : 'Set up'}</span>
                    <strong>{pinLabel(model)}</strong>
                    {model.reason && <small className="how">{model.reason}</small>}
                  </li>
                ))}
              </ul>
              {(catalog?.capabilities.warnings ?? []).length > 0 && (
                <p className="caveat">Registry warnings: {(catalog?.capabilities.warnings ?? []).join(' · ')}</p>
              )}
            </section>
            </>)}
          </>
        );
      case 'phones': {
        const capability = hello?.operations?.['phones.list'];
        const offered = capability ? supportsOperation(hello, 'phones.list', 1) : hello?.offers?.includes('phones.list');
        const scope = JSON.stringify([mode, connection?.lane?.value, hello?.identity.gateway, hello?.identity.sub]);
        return <Fragment key={scope}>
          {!hello ? <p>{offline}</p> : offered ? <Phones client={client} /> :
            <p>{capability?.available === false && hello.identity.token_type !== 'portal' ? ownerOnly : olderBob}</p>}
          {mode && canManageChannels && <PhoneCard invoke={invoke} server={mode === 'server'} />}
        </Fragment>;
      }
      case 'connections':
        return (
          <>
          <Folded simple={look.detail==='simple'} open={!hello} title="Where Bob runs">
            <ServerConnection invoke={invoke} onSaved={onConnectionSaved} onLoaded={connectionLoaded} />
          </Folded>
          {mode && canManageChannels && <section className="row-actions" aria-label="Phone">
            <button onClick={() => setPane('phones')}>Manage phones, Telegram and Discord</button>
          </section>}
          {mode === 'this_pc' && <SelfRepair invoke={invoke} settings onRepaired={onReconnect} />}
          {experts(<>
          {canManageChannels && <LinkedBobServer invoke={invoke} key={JSON.stringify([mode, connection?.lane?.value, hello?.identity.gateway, hello?.identity.sub])} />}
          <section className="set-card">
            <h3>Connection</h3>
            <label htmlFor="set-profile">Runtime profile</label>
            <div className="set-row">
              <select id="set-profile" value={profileChoice} onChange={(e) => setProfileChoice(e.target.value)}>
                {(profiles?.profiles ?? []).filter((profile) => profiles?.developer_mode || ['bob_server', 'bob_team'].includes(profile.id)).map((profile) => (
                  <option key={profile.id} value={profile.id} disabled={!profile.available}>
                    {profile.label}
                    {profile.available ? '' : ` · unavailable (${profile.reason ?? 'no reason reported'})`}
                  </option>
                ))}
              </select>
              <button type="button" disabled={!profiles || profileChoice === profiles.active} onClick={() => void applyProfile()}>
                Apply
              </button>
              <button type="button" onClick={onReconnect}>
                Reconnect
              </button>
            </div>
            {profileNote && <p className="notice">{profileNote}</p>}
            {replacedProblems.length > 0 && <details><summary>Recent problems in full</summary>
              <pre>{replacedProblems.map(row => new Date(row.at).toLocaleTimeString() + '  ' + row.text).join('\n')}</pre></details>}
            {(facts.length > 0 || profiles) && (
              <dl className="facts" data-testid="connection-facts">
                {facts.map(([label, value, code]) => (
                  <Fragment key={label}>
                    <dt>{label}</dt>
                    <dd>{code ? <code>{value}</code> : value}</dd>
                  </Fragment>
                ))}
                {profiles && (
                  <>
                    <dt>settings file</dt>
                    <dd>
                      <code>{profiles.settings.path}</code> · {profiles.settings.hardened ? 'user-only permissions' : 'NOT hardened'}
                    </dd>
                  </>
                )}
              </dl>
            )}
            {hello && (
              <dl className="facts">
                <dt>{mode === 'this_pc' ? 'Bob on this PC' : 'server'}</dt>
                <dd>
                  version {txt(hello.server?.version, 'not reported')} · boot {txt(hello.server?.boot, 'not reported')}
                </dd>
              </dl>
            )}
          </section>
            </>)}
          </>
        );
      case 'approvals':
        return (
          <>
          {mode === 'this_pc' && <PcPhoneApprovals invoke={invoke} />}
          <NewChatsStart client={client} catalog={catalog} />
          <section className="set-card">
            <h3>{look.detail==='simple' ? 'Approvals' : 'Approvals & scope'}</h3>
            {look.detail==='simple' && <p>Choose Mode beside the message box in a project chat.
              Suggest leaves actions for you to review later, while Approve asks before Bob changes or deletes files or runs commands that can make changes.
              Auto lets Bob edit files and run commands inside the project on his own, and Yolo also allows other commands and full internet access for up to two hours.</p>}
            {experts(<>
            <ApprovalPolicyEditor key={JSON.stringify([hello?.identity.gateway, hello?.identity.sub])} client={client} catalog={catalog} owner={ownerEligible(hello?.identity, catalog)} scope={JSON.stringify([hello?.identity.gateway, hello?.identity.sub])} />
            <ExecutionApprovals client={client} catalog={catalog} scope={JSON.stringify([hello?.identity.gateway, hello?.identity.sub])} owner={ownerEligible(hello?.identity, catalog)} />
            <p>
              {pendingApprovals} approval{pendingApprovals === 1 ? '' : 's'} waiting in Needs you. Only high-level items and emergencies should
              land there.
            </p>
            <dl className="facts">
              <dt>may touch</dt>
              <dd>{(hello?.identity.may_touch ?? []).join(', ') || 'not reported'}</dd>
              <dt>may not touch</dt>
              <dd>{(hello?.identity.may_not_touch ?? []).join(', ') || 'not reported'}</dd>
            </dl>
            <p className="subtle">These paths describe this identity's original scope. Approval policy can only restrict that authority further.</p>
            <YoloWarnings />
            </>)}
          </section>
          </>
        );
      case 'this_pc':
        return <PcLinkSettings invoke={invoke} />;
      case 'data':
        return (
          <section className="set-card">
            <h3>Data kept on this PC</h3>
            <p className="subtle">This PC keeps a copy of your settings and some of your work.</p>
            {experts(<>
            <dl className="facts">
              <dt>folder</dt>
              <dd>
                <code>{profiles?.data_root ?? 'not reported'}</code>
              </dd>
              <dt>calendar</dt>
              <dd>calendar.json — Tasks entries</dd>
              <dt>board</dt>
              <dd>board.json — Projects columns</dd>
              <dt>library</dt>
              <dd>library.json — Library apps</dd>
              <dt>sketches</dt>
              <dd>sketches.json — workflow sketches</dd>
              <dt>appearance</dt>
              <dd>{online ? 'Saved with your account and cached on this device' : 'Saved on this device'}</dd>
            </dl>
            <p className="subtle">No keys, tokens or passwords are stored in any of these.</p>
            </>)}
          </section>
        );
    }
  }

  return (
    <section className="settings" aria-label="Settings">
      <nav className="settings-nav" aria-label="Settings sections">
        <h2>Settings</h2>
        {PANES.filter(row => (row.id !== 'security' || recoveryOwner(hello?.identity)) && (row.id !== 'this_pc' || mode === 'server')).map((row) => (
          <button key={row.id} type="button" aria-pressed={pane === row.id} onClick={() => setPane(row.id)}>
            {row.id==='approvals' && look.detail==='simple' ? 'Approvals' : row.label}
          </button>
        ))}
      </nav>
      <div className="settings-pane">
        {pane === 'keys' && <p>Sign in to the services Bob uses to answer you.</p>}
        {pane === 'connections' && <p>Manage how your devices connect to Bob.</p>}
        {pane === 'this_pc' && <p>Choose whether your agents may work on this PC, where, and what they ask.</p>}
        {pane === 'approvals' && look.detail !== 'simple' && <p>Choose what Bob can do without asking you first.</p>}
        {pane === 'models' && <p>Choose which model answers for each agent.</p>}
        {pane === 'security' && <p>Protect your account and set up a way back in.</p>}
        {pane === 'account' && <p>Manage how you sign in to Bob.</p>}
        {panel()}{look.detail !== 'simple' && developerNotes}</div>
    </section>
  );
}

/** The server keeps the choice, and Bob himself has no tool for it. A server without it shows nothing here. */
const NEW_CHATS = 'new-chats';
export function NewChatsStart({ client, catalog }: { client: PortalClient; catalog: Catalog | null }) {
  const owner = useOwnerAction(client, catalog), [now, setNow] = useState<{ mode: string; revision: BuilderModeSet['expected_revision'] } | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const read = () => client.builderModeGet(NEW_CHATS).then(row => setNow(row?.conversation_id === NEW_CHATS && ['approve', 'auto'].includes(row.mode) ? { mode: row.mode, revision: row.revision } : null), () => setNow(null));
  useEffect(() => { void read(); }, [client]);
  if (!now) return null;
  async function choose(mode: 'approve' | 'auto') {
    if (!now || busy || mode === now.mode) return;
    setBusy(true); setError('');
    try {
      const row = await owner.run('builder.mode.set', { conversation_id: NEW_CHATS, requested_mode: mode }, () => client.builderModeSet({ conversation_id: NEW_CHATS, mode, expected_revision: now.revision, request_key: crypto.randomUUID() }));
      setNow({ mode: row.mode, revision: row.revision });
    } catch (e) { if (toPortalError(e).code !== 'owner_cancelled') { setError(portalMessage(e)); await read(); } }
    finally { setBusy(false); }
  }
  return <section className="set-card" aria-label="New chats with the Builder">
    <h3>New chats with the Builder</h3>
    <div className="set-choice"><span id="new-chats-start">New chats start in:</span>
      <div className="seg" role="group" aria-labelledby="new-chats-start">{([['approve', 'Ask first'], ['auto', 'Auto']] as const).map(([mode, name]) =>
        <button key={mode} type="button" aria-pressed={now.mode === mode} aria-disabled={busy} onClick={() => void choose(mode)}>{name}</button>)}</div></div>
    <p className="subtle">{now.mode === 'auto' ? 'Bob changes files and runs commands inside the project on his own. Every reply has an Undo. Internet still asks.' : 'Bob asks before he changes files or runs commands that can change something.'} Chats you already have keep their mode. This PC has its own setting.</p>
    {error && <p role="alert">{error}</p>}{owner.dialog}
  </section>;
}

// The yolo dialogs' "Don't show this again" is undone here.
function YoloWarnings() {
  const [skipped, setSkipped] = useState(anyYoloSkipped());
  useEffect(() => {
    const changed = () => setSkipped(anyYoloSkipped());
    window.addEventListener('bob-yolo-skip-changed', changed);
    return () => window.removeEventListener('bob-yolo-skip-changed', changed);
  }, []);
  return <p>Yolo warnings: {skipped ? 'hidden' : 'shown'}.{skipped && <> <button type="button" onClick={resetYoloSkips}>Show yolo warnings again</button></>}</p>;
}
