import { useId, useLayoutEffect, useRef, useState } from 'react';
import { monthGrid, parseYmd, ymd } from './calendar';
import { useLook } from './look/store';

const pad = (n: number) => String(n).padStart(2, '0');

export function readTime(text: string): string | null {
  const match = /^(\d{1,2})(?::?(\d{2}))?\s*(?:([ap])m?)?$/i.exec(text.trim());
  if (!match || (!match[2] && !match[3])) return null;
  let hour = Number(match[1]);
  const minute = Number(match[2] ?? 0);
  if (minute > 59 || hour > 23) return null;
  if (match[3]) {
    if (hour < 1 || hour > 12) return null;
    hour = hour % 12 + (match[3].toLowerCase() === 'p' ? 12 : 0);
  }
  return pad(hour) + ':' + pad(minute);
}

function dateOrder(locale?: string) {
  return new Intl.DateTimeFormat(locale, { calendar: 'gregory' }).formatToParts(new Date(2026, 11, 30))
    .map(p => p.type).filter(p => p === 'year' || p === 'month' || p === 'day');
}

export function readDate(text: string, today = new Date(), locale?: string): string | null {
  const input = text.trim().toLowerCase();
  if (input === 'today' || input === 'tomorrow') {
    return ymd(new Date(today.getFullYear(), today.getMonth(), today.getDate() + Number(input === 'tomorrow')));
  }
  let year = today.getFullYear(), month: number, day: number;
  const named = /^(?:(\d{1,2})\s+([^\d\s,]+)|([^\d\s,]+)\s+(\d{1,2}))(?:,?\s+(\d{4}))?$/u.exec(input);
  if (named) {
    const name = (named[2] || named[3]).replace(/\.$/, '');
    const formats = [locale, 'en'].flatMap(lang => (['short', 'long'] as const).map(style =>
      new Intl.DateTimeFormat(lang, { calendar: 'gregory', month: style })));
    month = 1;
    while (month <= 12 && !formats.some(f =>
      f.format(new Date(2026, month - 1, 1)).toLowerCase().replace(/\.$/, '') === name)) month++;
    day = Number(named[1] || named[4]);
    if (named[5]) year = Number(named[5]);
  } else if (/^\d{4}-\d\d-\d\d$/.test(input)) {
    [year, month, day] = input.split('-').map(Number);
  } else {
    let order = dateOrder(locale);
    let parts: string[];
    if (/^\d{8}$/.test(input)) {
      let pos = 0;
      parts = order.map(key => {
        const start = pos;
        pos += key === 'year' ? 4 : 2;
        return input.slice(start, pos);
      });
    } else {
      if (!/^\d{1,4}([./-])\d{1,2}(?:\1\d{1,4})?$/.test(input)) return null;
      parts = input.split(/[./-]/);
      if (parts.length === 2) order = order.filter(key => key !== 'year');
    }
    if (parts.some((part, i) => order[i] === 'year' ? part.length !== 4 : part.length > 2)) return null;
    if (order.includes('year')) year = Number(parts[order.indexOf('year')]);
    month = Number(parts[order.indexOf('month')]);
    day = Number(parts[order.indexOf('day')]);
    if (parts.length === 2 && month > 12 && day <= 12) [day,month] = [month,day];
  }
  let result = year + '-' + pad(month) + '-' + pad(day);
  // Without a year people mean the date that is near: "2 jan" typed in December is next January.
  if (!/\d{4}/.test(input) && result < ymd(new Date(today.getFullYear(), today.getMonth() - 6, today.getDate()))) {
    year++;
    result = year + '-' + pad(month) + '-' + pad(day);
  }
  return year >= 1000 && year <= 9999 && ymd(parseYmd(result)) === result ? result : null;
}

type Props = {
  label: string; value: string; onChange: (value: string) => void;
  required?: boolean; disabled?: boolean; min?: string;
};

export function DateField(props: Props) { return <CalendarField {...props} kind="date" />; }
export function TimeField(props: Props) { return <CalendarField {...props} kind="time" />; }

function CalendarField({ kind, label, value, onChange, disabled, required, min }: Props & { kind: 'time' | 'date' }) {
  const id = useId();
  const [picker, setPicker] = useState<Date | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const clock = useLook().look.thread.clock;
  const date = kind === 'date';
  const hour12 = clock === 'auto' ? new Intl.DateTimeFormat(undefined, {hour:'numeric'}).resolvedOptions().hour12 : clock === '12';
  const example = date ? dateOrder().map(k => ({year:'2026',month:'12',day:'30'})[k]).join('/') : hour12 ? '9 pm' : '21:00';
  const prettyTime = (v: string) => {
    const h = Number(v.slice(0, 2));
    return hour12 ? (h % 12 || 12) + v.slice(2) + (h < 12 ? ' AM' : ' PM') : v;
  };
  const previewTime = (v: string) => {
    if (v === '00:00') return prettyTime(v) + ' · midnight';
    if (v === '12:00') return prettyTime(v) + ' · noon';
    const hour = Number(v.slice(0, 2));
    return prettyTime(v) + (hour < 12 ? ' in the morning' : hour < 18 ? ' in the afternoon' : ' in the evening');
  };
  const prettyDate = (v: string) => parseYmd(v).toLocaleDateString(undefined,
    {calendar:'gregory',weekday:'long',year:'numeric',month:'long',day:'numeric'});
  const display = !value ? '' : date ? dateOrder().map(k =>
    ({year:value.slice(0,4),month:value.slice(5,7),day:value.slice(8)})[k]).join('/') : prettyTime(value);
  const raw = draft ?? display;
  const parse = (text: string) => !text ? '' : date ? readDate(text) : readTime(text);
  const parsed = draft === null ? value : parse(raw);
  const error = disabled ? '' : parsed === null ? 'Could not read that ' + kind + '. Try ' + example + '.'
    : parsed && min && parsed < min ? 'Choose ' + prettyDate(min) + ' or later.'
    : !parsed && required ? 'Enter a ' + kind + '.' : '';
  function select(next:string) {
    setDraft(null);
    onChange(next);
    setPicker(null);
    document.getElementById(id)?.focus();
  }
  const shift = (n:number) => picker && setPicker(new Date(picker.getFullYear(),picker.getMonth()+n,1));
  const list = useRef<HTMLDivElement>(null);
  const today = ymd(new Date());
  const times = Array.from({length:96},(_,i)=>pad(Math.floor(i/4))+':'+pad(i%4*15));
  if (!date && parsed && !times.includes(parsed)) times.push(parsed);
  const choices = () => Array.from(list.current?.querySelectorAll<HTMLButtonElement>('button[aria-pressed]') ?? []);
  useLayoutEffect(()=>{
    if (!picker) return;
    const items = choices();
    const selected = items.find(button=>button.getAttribute('aria-pressed')==='true') ??
      items.find(button=>button.getAttribute('aria-current')==='date') ?? items.find(button=>!button.disabled);
    selected?.scrollIntoView?.({block:'nearest'});
  },[picker]);
  return <div className="calendar-field" onKeyDown={event=>{
    if (!picker) return;
    if (event.key==='Escape') {
      event.preventDefault();
      event.stopPropagation();
      setPicker(null);
      document.getElementById(id)?.focus();
      return;
    }
    const step = event.key==='ArrowUp' ? date ? -7 : -1 : event.key==='ArrowDown' ? date ? 7 : 1 :
      event.key==='ArrowLeft' ? -1 : event.key==='ArrowRight' ? 1 : 0;
    if (!step) return;
    event.preventDefault();
    const items = choices();
    const index = items.indexOf(event.target as HTMLButtonElement);
    const next = index<0 ? items.find(b=>b.getAttribute('aria-pressed')==='true') ??
      items.find(b=>b.getAttribute('aria-current')==='date') ?? items.find(b=>!b.disabled) : items[index+step];
    if (next && !next.disabled) next.focus();
    else if (date && !next && index>=0) {
      const day = parseYmd(items[index].value);
      day.setDate(day.getDate()+step);
      if (min && ymd(day)<min) return;
      setPicker(day);
      requestAnimationFrame(()=>choices().find(b=>b.value===ymd(day))?.focus());
    }
  }}>
    <label htmlFor={id}>{label}</label>
    <div className="calendar-input">
      <input type="text" id={id} value={raw} required={required} disabled={disabled} autoComplete="off"
        data-empty={!raw || undefined} aria-invalid={!!error} aria-describedby={id + '-result'}
        ref={node => node?.setCustomValidity(error)}
        onFocus={e => e.target.select()}
        onChange={e => {
          const text = e.target.value;
          setDraft(text);
          const next = parse(text);
          if (next !== null && (next || !required)) onChange(next);
        }}
        onBlur={() => { if (!error) setDraft(null); }} />
      <button type="button" disabled={disabled} aria-label={'Choose ' + label.toLowerCase()} aria-expanded={!!picker}
        onClick={()=>setPicker(picker ? null : date && parsed ? parseYmd(parsed) : new Date())}>Pick</button>
    </div>
    {picker && !disabled && <div className={date?'day-choices':'time-choices'} role="group" aria-label={label+' picker'} ref={list}>
      {date ? <>
        <button type="button" aria-label="Previous month" onClick={()=>shift(-1)}>‹</button>
        <strong>{picker.toLocaleDateString(undefined,{month:'long',year:'numeric'})}</strong>
        <button type="button" aria-label="Next month" onClick={()=>shift(1)}>›</button>
        {['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].map(day=><small key={day}>{day}</small>)}
        {monthGrid(picker.getFullYear(),picker.getMonth()).map(day=>
          <button type="button" key={day} value={day} aria-current={day===today?'date':undefined} aria-label={prettyDate(day)} aria-pressed={day===parsed}
            disabled={!!min && day<min} onClick={()=>select(day)}>{Number(day.slice(-2))}</button>)}
      </> : times.sort().map(time=>{
        return <button type="button" key={time} aria-pressed={time===parsed} onClick={()=>select(time)}>{prettyTime(time)}</button>;
      })}
    </div>}
    <small id={id + '-result'} role="status" className={error ? 'error' : 'subtle'}>
      {error || (parsed && (date ? prettyDate(parsed) : previewTime(parsed)))}
    </small>
  </div>;
}
