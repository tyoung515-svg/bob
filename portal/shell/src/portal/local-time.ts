/** Display only: wire timestamps and diagnostic UTC values stay unchanged. */
export function localMessageTime(value: string, now = new Date(), clock = 'auto'): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const time = date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12:clock === 'auto' ? undefined : clock === '12' });
  return date.toDateString() === now.toDateString()
    ? time
    : `${date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })} · ${time}`;
}

/** The day where this PC is, which late in the evening is not the day in the saved time. */
export function localDay(value: string): string {
  const date = new Date(value);
  return Number.isNaN(+date) ? value : date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

export function localSessionTime(date = new Date()): string {
  return date.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/** Message dates live on the day divider. Contacts use calendar days, even across DST. */
export function chatTime(value: string, clock: string, contact = false, now = new Date(Date.now())) {
  const date = new Date(value);
  if (!Number.isFinite(+date)) return '';
  if (contact && date.toDateString() !== now.toDateString()) {
    const day = (d: Date) => Date.UTC(d.getFullYear(),d.getMonth(),d.getDate());
    return day(now)-day(date) < 7*86400000
      ? date.toLocaleDateString(undefined,{weekday:'short'})
      : date.getDate()+' '+date.toLocaleDateString(undefined,{month:'short'});
  }
  return date.toLocaleTimeString(undefined,{hour:'numeric',minute:'2-digit',hour12:clock==='auto'?undefined:clock==='12'});
}
