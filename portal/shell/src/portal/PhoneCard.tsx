import { Protected } from './look/Protected';
import { useEffect, useRef, useState } from 'react';
import type { RefObject } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import { portalMessage, toPortalError } from './portal-protocol';

type Kind = 'telegram' | 'discord';
type Choice = 'notify' | 'decide';
type Fault = { code: string; detail: string };
type Link = { state: 'online' | 'connecting' | 'token_rejected' | 'stopped'; since: number };
// Native code converts every identifier to decimal text before IPC.
type Status = { ok: true; enrolled: boolean; bot: { id: string; username: string } | null;
  account_ids: string[]; approvals: Choice | null; privacy_notice: string; link?: Link | null };
type Pair = { pair_code: string; expires_at: number; expires_in_seconds: number };
type Action = { kind: 'set_token' | 'options'; approvals: Choice; preserveChoice?: boolean } | { kind: 'unpair'; accountId: string } | { kind: 'pair' | 'clear' };
type Part = { status: Status | null; choice: Choice | null; error: Fault | null; waiting: string; note: string;
  setup: boolean; confirm: boolean; retry: Action | null };
const kinds: Kind[] = ['telegram', 'discord'];
const title = { telegram: 'Telegram', discord: 'Discord' };
export const PHONE_PRIVACY = "Telegram bot chats are not end-to-end encrypted, and chat text and announcement summaries pass through Telegram's servers.";
export const DISCORD_PRIVACY = "Discord bot chats are not end-to-end encrypted, and chat text and announcement summaries pass through Discord's servers.";
export const PHONE_AVAILABILITY = 'The phone reaches Bob only while this PC is on and the Bob app is open. When the app is closed, Bob stops and the phone gets no answer.';
const privacy = { telegram: PHONE_PRIVACY, discord: DISCORD_PRIVACY };
const ids = (status: Status) => status.account_ids;
const initial = (): Part => ({ status: null, choice: null, error: null, waiting: '', note: '', setup: false, confirm: false, retry: null });
const messages = { set_token: 'Connecting…', options: 'Saving the phone choice…', pair: 'Making a pairing code…', unpair: 'Removing the phone…', clear: 'Disconnecting…' };
const done = { set_token: 'The bot is connected. Pair a phone to use it.', options: 'The phone choice was saved.', pair: 'The pairing code is ready.', unpair: 'The phone was removed.', clear: 'The bot is disconnected.' };

function TokenField({ channel, input, disabled }: { channel: Kind; input: RefObject<HTMLInputElement>; disabled: boolean }) {
  useEffect(() => {
    const node = input.current;
    return () => { if (node) node.value = ''; };
  }, [input]);
  return <fieldset disabled={disabled}>
    <label htmlFor={`phone-${channel}-token`}>Bot token</label>
    <input id={`phone-${channel}-token`} ref={input} type="password" autoComplete="off" autoCapitalize="none" spellCheck={false} />
  </fieldset>;
}

function LinkState({ channel, status }: { channel: Kind; status: Status }) {
  const name = `${channel === 'telegram' ? '@' : ''}${status.bot?.username}`;
  const link = status.link;
  let sentence = `The bot is connected as ${name}.`;
  if (link?.state === 'online') sentence = `Online as ${name}.`;
  if (link?.state === 'connecting') sentence = `Connecting as ${name}. This usually takes a few seconds. If it stays like this, check this PC's internet connection.`;
  if (link?.state === 'token_rejected') sentence = channel === 'telegram'
    ? 'Telegram refused the bot token, so the bot is off. Paste a new token from BotFather to turn it on again.'
    : "Discord refused the bot token, so the bot is off. Reset the token on your application's Bot page in the Discord Developer Portal and paste the new one.";
  if (link?.state === 'stopped') sentence = 'The bot is off: its service on this PC stopped.';
  const off = link && (link.state === 'stopped' || link.state === 'token_rejected');
  const since = off ? new Date(link.since * 1000) : null;
  const today = new Date(Date.now());
  const sameDay = since && since.getFullYear() === today.getFullYear() && since.getMonth() === today.getMonth() && since.getDate() === today.getDate();
  return <p role="status" aria-live="polite">{sentence}{since && <> Off since <time dateTime={since.toISOString()}>{sameDay
    ? since.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
    : since.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</time>.</>}</p>;
}

export function PhoneCard({ invoke, server = false }: { invoke: NativeInvoke; server?: boolean }) {
  const [parts, setParts] = useState<Record<Kind, Part>>({ telegram: initial(), discord: initial() });
  const [busy, setBusy] = useState(false);
  const [pair, setPair] = useState<(Pair & { channel: Kind; deadline: number; before: string[] }) | null>(null);
  const [now, setNow] = useState(Date.now());
  // Credentials live only in uncontrolled inputs and the in-flight IPC call.
  const tokens = { telegram: useRef<HTMLInputElement>(null), discord: useRef<HTMLInputElement>(null) };
  const disconnects = { telegram: useRef<HTMLButtonElement>(null), discord: useRef<HTMLButtonElement>(null) };
  const confirms = { telegram: useRef<HTMLButtonElement>(null), discord: useRef<HTMLButtonElement>(null) };
  const results = { telegram: useRef<HTMLParagraphElement>(null), discord: useRef<HTMLParagraphElement>(null) };
  const alerts = { telegram: useRef<HTMLParagraphElement>(null), discord: useRef<HTMLParagraphElement>(null) };
  const alive = useRef(false), running = useRef(false), focusResult = useRef<Kind | null>(null);
  const returnFocus = useRef<Kind | null>(null), focusSetup = useRef<Kind | null>(null);
  const quiet = useRef<Promise<void> | null>(null);

  function update(channel: Kind, patch: Partial<Part>) {
    if (alive.current) setParts(old => ({ ...old, [channel]: { ...old[channel], ...patch } }));
  }
  async function command<T>(channel: Kind, name: string, args?: Record<string, unknown>): Promise<T> {
    const value = await invoke<T | { ok: false; error: Fault }>(name, { ...args, kind: channel });
    if ((value as { ok: boolean }).ok === false) throw (value as { ok: false; error: Fault }).error;
    return value as T;
  }
  function receive(channel: Kind, next: Status, syncChoice: boolean) {
    update(channel, { status: next, ...(syncChoice ? { choice: next.approvals } : {}) });
  }
  async function read(channel: Kind, syncChoice: boolean) {
    const next = await command<Status>(channel, 'runtime_channel_status');
    receive(channel, next, syncChoice);
    return next;
  }
  async function run(channel: Kind, message: string, work: () => Promise<void>, focus = true) {
    if (running.current || !alive.current || server) return;
    running.current = true; setBusy(true);
    update(channel, { waiting: message, error: null, note: '' });
    try { await quiet.current; if (alive.current) await work(); }
    catch (reason) {
      const failure = toPortalError(reason);
      update(channel, { error: failure, ...(failure.code !== 'channel_service_failed' ? { retry: null } : {}) });
    } finally {
      running.current = false;
      if (alive.current) { focusResult.current = focus ? channel : null; setBusy(false); update(channel, { waiting: '' }); }
    }
  }
  useEffect(() => {
    alive.current = true;
    if (!server) void (async () => {
      for (const channel of kinds) {
        if (!alive.current) break;
        await run(channel, 'Reading the phone settings…', async () => { await read(channel, true); }, false);
      }
    })();
    return () => { alive.current = false; for (const channel of kinds) if (tokens[channel].current) tokens[channel].current!.value = ''; };
  }, [invoke, server]);
  useEffect(() => {
    const channel = focusResult.current;
    if (!busy && channel) {
      focusResult.current = null;
      (parts[channel].error ? alerts[channel].current : results[channel].current)?.focus();
    }
  }, [busy, parts]);
  useEffect(() => { for (const channel of kinds) if (parts[channel].confirm) confirms[channel].current?.focus(); }, [parts.telegram.confirm, parts.discord.confirm]);
  useEffect(() => {
    if (returnFocus.current && !parts[returnFocus.current].confirm) {
      disconnects[returnFocus.current].current?.focus(); returnFocus.current = null;
    }
    if (focusSetup.current) { tokens[focusSetup.current].current?.focus(); focusSetup.current = null; }
  }, [parts]);
  useEffect(() => {
    if (!pair || server) return;
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    const expiry = window.setTimeout(() => {
      setPair(null); update(pair.channel, { note: 'The pairing code expired. Choose Pair a phone for a new code.' });
    }, Math.max(0, pair.deadline - Date.now()));
    const poll = window.setInterval(() => {
      if (Date.now() >= pair.deadline || running.current || quiet.current || !alive.current) return;
      quiet.current = read(pair.channel, false).then(next => {
        if (alive.current && (!next.enrolled || ids(next).some(id => !pair.before.includes(id)))) {
          setPair(null); update(pair.channel, { note: next.enrolled ? 'The phone is paired.' : 'The bot is disconnected.' });
        }
      }).catch(() => undefined).finally(() => { quiet.current = null; });
    }, 3000);
    return () => { window.clearInterval(tick); window.clearInterval(poll); window.clearTimeout(expiry); };
  }, [pair, server, invoke]);

  function pollLink(channel: Kind) {
    const status = parts[channel].status;
    if (server || !status?.enrolled || !status.link || pair?.channel === channel) return;
    let cancelled = false;
    let pending = false;
    const timer = window.setInterval(() => {
      if (pending || cancelled || !alive.current || running.current || document.visibilityState === 'hidden') return;
      pending = true;
      // Queue behind the same single-flight used by pairing. Two due kinds both get
      // a turn, but an owner action takes priority over queued background work.
      const previous = quiet.current;
      const flight = (async () => {
        await previous;
        if (cancelled || !alive.current || running.current || document.visibilityState === 'hidden') return;
        await read(channel, false);
      })().catch(() => undefined).finally(() => { pending = false; if (quiet.current === flight) quiet.current = null; });
      quiet.current = flight;
    }, status.link.state === 'connecting' ? 5000 : 30000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }
  // Each kind keeps its own cadence even when the other changes state or pairs.
  useEffect(() => pollLink('telegram'), [server, invoke, pair?.channel === 'telegram',
    parts.telegram.status?.enrolled, parts.telegram.status?.link?.state]);
  useEffect(() => pollLink('discord'), [server, invoke, pair?.channel === 'discord',
    parts.discord.status?.enrolled, parts.discord.status?.link?.state]);

  async function act(channel: Kind, action: Action) {
    if (running.current || !alive.current || server) return;
    const part = parts[channel];
    // Take and clear credentials before waiting for even an earlier status read.
    let value: string | undefined;
    if (action.kind === 'set_token') {
      value = tokens[channel].current?.value.trim();
      if (tokens[channel].current) tokens[channel].current!.value = '';
    }
    // "Use new token" and "Start it again" reuse two commands; they must not read as a first connection or a saved choice.
    const again = (action.kind === 'set_token' || action.kind === 'options') && action.preserveChoice;
    await run(channel, again ? (action.kind === 'set_token' ? 'Saving the new token…' : 'Starting the bot…') : messages[action.kind], async () => {
      update(channel, { retry: action });
      if (action.kind === 'set_token') {
        if (!value) throw { code: 'token_required', detail: channel === 'discord' ? "Paste the bot token from your application's Bot page in the Discord Developer Portal." : 'Paste the bot token from BotFather.' };
        receive(channel, await command<Status>(channel, 'runtime_channel_set_token', { token: value, approvals: action.approvals }), !action.preserveChoice);
      } else if (action.kind === 'options') {
        receive(channel, await command<Status>(channel, 'runtime_channel_options', { approvals: action.approvals }), !action.preserveChoice);
      } else if (action.kind === 'pair') {
        const next = await command<Pair>(channel, 'runtime_channel_pair');
        if (alive.current) {
          const time = Date.now(); setNow(time);
          setPair({ ...next, channel, deadline: Math.min(next.expires_at * 1000, time + next.expires_in_seconds * 1000), before: part.status ? ids(part.status) : [] });
        }
      } else {
        await command(channel, `runtime_channel_${action.kind}`, action.kind === 'unpair' ? { accountId: action.accountId } : undefined);
        if (alive.current) {
          if (action.kind === 'clear') {
            setPair(old => old?.channel === channel ? null : old);
            update(channel, { confirm: false, choice: null, setup: false,
              status: { ok: true, enrolled: false, bot: null, account_ids: [], approvals: null, privacy_notice: part.status?.privacy_notice ?? privacy[channel] } });
          }
          await read(channel, true);
        }
      }
      update(channel, { retry: null, note: again ? (action.kind === 'set_token' ? 'The new token was saved. The bot is starting.' : 'The bot is starting again.') : done[action.kind] });
    });
  }
  return <Protected label="Telegram and Discord"><section className="set-card phone-card" aria-label="Phone">
    <h3>Telegram and Discord</h3>
    {server ? <p>Set up a phone on the Bob server itself.</p> : <>
      {kinds.map(channel => {
        const { status, choice, error, waiting, note, setup, confirm, retry } = parts[channel];
        const unavailable = error && (['channel_not_supported', 'channel_this_pc_only'].includes(error.code) || channel === 'discord' && error.code === 'channel_not_available');
        const activePair = pair?.channel === channel ? pair : null;
        const remaining = activePair ? Math.max(0, Math.ceil((activePair.deadline - now) / 1000)) : 0;
        const options = <fieldset disabled={busy || confirm}>
          <legend>Choose what the phone may do.</legend>
          <label><input type="radio" name={`phone-${channel}-approvals`} value="notify" checked={choice === 'notify'} onChange={() => update(channel, { choice: 'notify' })} />Tell me only</label>
          <p>The phone is told when something needs you or finishes; you decide in the app.</p>
          <label><input type="radio" name={`phone-${channel}-approvals`} value="decide" checked={choice === 'decide'} onChange={() => update(channel, { choice: 'decide' })} />Let me approve from the phone</label>
          <p>{channel === 'discord' ? 'The phone can also approve or reject, by typing the command each card shows.' : 'The phone can also approve or reject.'}</p>
        </fieldset>;
        return <section key={channel} aria-label={title[channel]}>
          <h4>{title[channel]}</h4>
          <p role="status" tabIndex={-1} ref={results[channel]}>{waiting || note}</p>
          {error && <p role="alert" tabIndex={-1} ref={alerts[channel]}>{portalMessage(error)}</p>}
          {!unavailable && <>
            {status?.enrolled === false && !setup && <p>Not connected. <button type="button" disabled={busy} onClick={() => { focusSetup.current = channel; update(channel, { setup: true }); }}>Connect {title[channel]}</button></p>}
            {status?.enrolled === false && setup && <>
              {channel === 'telegram' ? <ol><li>Make a bot with BotFather in Telegram.</li><li>Paste its token here.</li><li>Choose what the phone may do.</li></ol> : <>
                <ol><li>In the Discord Developer Portal, create an application, open its Bot page and copy the bot's token.</li>
                  <li>Add the bot to a server you are in. A private server of your own is fine. Discord needs this before you can message the bot.</li>
                  <li>Paste the token here and choose what the phone may do.</li></ol>
                <p>Bob answers only in a direct message with the bot. It ignores messages in server channels. No switches under Privileged Gateway Intents are needed.</p>
              </>}
              <TokenField channel={channel} input={tokens[channel]} disabled={busy || confirm} />
              {options}
              <button type="button" disabled={busy || !choice} onClick={() => choice && void act(channel, { kind: 'set_token', approvals: choice })}>Connect</button>
            </>}
            {status?.enrolled && <>
              <LinkState channel={channel} status={status} />
              {status.link?.state === 'token_rejected' && <>
                <TokenField channel={channel} input={tokens[channel]} disabled={busy || confirm} />
                <button type="button" disabled={busy || confirm} onClick={() => status.approvals && void act(channel, { kind: 'set_token', approvals: status.approvals, preserveChoice: true })}>Use new token</button>
              </>}
              {status.link?.state === 'stopped' && <button type="button" disabled={busy || confirm} onClick={() => status.approvals && void act(channel, { kind: 'options', approvals: status.approvals, preserveChoice: true })}>Start it again</button>}
              <p>The current choice is {status.approvals === 'notify' ? 'Tell me only' : 'Let me approve from the phone'}.</p>
              {options}
              <button type="button" disabled={busy || confirm || !choice || choice === status.approvals} onClick={() => choice && void act(channel, { kind: 'options', approvals: choice })}>Save phone choice</button>
              <p>{channel === 'telegram' ? 'A number is what Telegram gives for each phone account, not a name.' : 'A number is what Discord gives for each account, not a name.'}</p>
              {ids(status).length ? <ul>{ids(status).map(id => <li key={id}>{id} <button type="button" aria-label={`Remove phone ${id}`} disabled={busy || confirm} onClick={() => void act(channel, { kind: 'unpair', accountId: id })}>Remove</button></li>)}</ul> : <p>No phones are paired.</p>}
              <button type="button" disabled={busy || confirm} onClick={() => void act(channel, { kind: 'pair' })}>Pair a phone</button>
              <button type="button" ref={disconnects[channel]} disabled={busy || confirm} onClick={() => update(channel, { confirm: true })}>Disconnect</button>
              {activePair && remaining > 0 && <div>
                <p className="phone-pair-code"><strong>{activePair.pair_code}</strong></p>
                <p>{Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, '0')} left.</p>
                <p>{channel === 'telegram' ? 'Open Telegram on the phone, find the bot, and send it this code.' : 'Open Discord on the phone, open a direct message with the bot, and send it this code.'}</p>
                <p className="phone-pair-link">{channel === 'telegram' ? `https://t.me/${status.bot?.username}?start=${activePair.pair_code}` : `https://discord.com/users/${status.bot?.id}`}</p>
                {channel === 'discord' && <p>This opens the bot's profile, where you can start the message.</p>}
              </div>}
              {confirm && <div role="group" aria-label="Confirm disconnect">
                <p>Disconnecting {title[channel]} stops the bot, unpairs every phone, and removes the token from this PC.</p>
                <button type="button" ref={confirms[channel]} disabled={busy} onClick={() => void act(channel, { kind: 'clear' })}>Confirm disconnect</button>
                <button type="button" disabled={busy} onClick={() => { returnFocus.current = channel; update(channel, { confirm: false }); }}>Cancel</button>
              </div>}
            </>}
            {error?.code === 'channel_service_failed' && retry && <>
              {retry.kind === 'set_token' && <p>Paste the token again to retry connecting with the same phone choice.</p>}
              <button type="button" disabled={busy} onClick={() => void act(channel, retry)}>Retry</button>
            </>}
            {!status && !busy && <button type="button" onClick={() => void run(channel, 'Reading the phone settings…', async () => { await read(channel, true); })}>Try again</button>}
          </>}
          <p>{status?.privacy_notice ?? privacy[channel]}</p>
        </section>;
      })}
      <p>{PHONE_AVAILABILITY}</p>
    </>}
  </section></Protected>;
}
