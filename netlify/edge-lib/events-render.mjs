/* Server-side copy of the /events list, so the HTML that search engines crawl has the
 * listings in it instead of "Loading upcoming events…". Used by the events-prerender
 * edge function. js/live-events.js still runs in the browser and re-renders the same
 * list with its date controls and My list buttons; keep the two in step (same data,
 * same filters, same dedupe, same card markup for body.dc pages).
 */
const TZ = 'America/New_York';

// Credit where it's due: same names as js/live-events.js.
const CREDIT = {
  'Provincetown': 'Provincetown Chamber of Commerce', 'Eastham': 'Eastham Chamber of Commerce',
  'Orleans': 'Orleans Chamber of Commerce', 'Brewster': 'Brewster Chamber of Commerce',
  'Chatham': 'Chatham Chamber of Commerce', 'Harwich': 'Harwich Chamber of Commerce',
  'Dennis': 'Dennis Chamber of Commerce', 'Yarmouth': 'Yarmouth Chamber of Commerce',
  'Hyannis': 'Hyannis Area Chamber of Commerce', 'Mashpee': 'Mashpee Chamber of Commerce',
  'Bourne': 'Cape Cod Canal Region Chamber of Commerce', 'Provincetown Events': 'Ptownie.com',
  'Heritage Museums': 'Heritage Museums & Gardens', 'Highfield Hall': 'Highfield Hall & Gardens',
  'Payomet': 'Payomet Performing Arts Center', 'Melody Tent': 'Cape Cod Melody Tent'
};
const DOT = '<span class=dot aria-hidden=true> · </span>';
const PICT = /[\u{1F000}-\u{1FAFF}☀-➿️]\s*/gu;

export function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || '')) ? String(u) : '');
const norm = (t) => String(t || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
const fmtUTC = (k, o) => new Intl.DateTimeFormat('en-US', Object.assign({ timeZone: 'UTC' }, o)).format(new Date(k + 'T12:00:00Z'));

export function dayKey(d) {
  return new Intl.DateTimeFormat('en-CA', { timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit' }).format(d);
}
const isDateOnly = (e) => /T00:00(:00)?(\.0+)?(Z|\+00:00)$/.test(String(e.start || ''));
const eventDay = (e) => (isDateOnly(e) ? String(e.start).slice(0, 10) : dayKey(new Date(e.start)));
function endDay(e) { const t = e.end ? Date.parse(e.end) : NaN; return isNaN(t) ? eventDay(e) : dayKey(new Date(t)); }
const eventSortTime = (e) => (isDateOnly(e) ? Date.parse(String(e.start).slice(0, 10) + 'T12:00:00Z') : Date.parse(e.start));
function shiftDay(k, n) { const d = new Date(k + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }

function dayLabel(k, now) {
  const today = dayKey(now), tmr = dayKey(new Date(now.getTime() + 864e5));
  const pretty = fmtUTC(k, { weekday: 'long', month: 'long', day: 'numeric' });
  return k === today ? 'Today · ' + pretty : k === tmr ? 'Tomorrow · ' + pretty : pretty;
}
const dlh = (k, now) => esc(dayLabel(k, now)).replace(' · ', DOT);
function timeLabel(e) {
  const t = String(e.time || '').split('·').pop().trim();
  if (/AM|PM/.test(t)) return t;
  return fmtUTC(eventDay(e), { weekday: 'short', month: 'short', day: 'numeric' });
}

// Same date ranges as the page's controls (?when=today|weekend|week or ?date=YYYY-MM-DD).
export function rangeFor(when, now) {
  const today = dayKey(now);
  if (/^\d{4}-\d{2}-\d{2}$/.test(when || '')) return [when, when];
  if (when === 'today') return [today, today];
  if (when === 'week') return [today, shiftDay(today, 6)];
  if (when === 'weekend') {
    const dow = new Date(today + 'T12:00:00Z').getUTCDay();
    if (dow === 0) return [today, today];
    if (dow === 6) return [today, shiftDay(today, 1)];
    const fri = shiftDay(today, 5 - dow);
    return [fri, shiftDay(fri, 2)];
  }
  return ['', ''];
}

// Merge events.json + curated.json, drop past and duplicate listings, sort by start.
export function prepare(eventsJson, curatedJson, now) {
  const all = [].concat((eventsJson && eventsJson.events) || [], (curatedJson && curatedJson.events) || []);
  const nowMs = now.getTime(), cutoff = nowMs - 2 * 3600 * 1000, today = dayKey(now);
  const seenId = {}, byDay = {}, out = [];
  for (const e of all) {
    if (!e || !e.start || !e.title) continue;
    const t = Date.parse(e.start);
    if (isNaN(t)) continue;
    const day = eventDay(e);
    const endT = e.end ? Date.parse(e.end) : NaN;
    if (!isNaN(endT) ? endT < nowMs : (isDateOnly(e) ? day < today : t < cutoff)) continue;
    const n = norm(e.title), seen = byDay[day] || (byDay[day] = []);
    if ((e.id && seenId[e.id]) || seen.some((s) =>
      s === n || (Math.min(s.length, n.length) >= 12 && (s.indexOf(n) >= 0 || n.indexOf(s) >= 0)))) continue;
    if (e.id) seenId[e.id] = 1;
    seen.push(n);
    out.push(e);
  }
  out.sort((a, b) => eventSortTime(a) - eventSortTime(b));
  return out;
}

function card(e) {
  const where = [e.venue, e.town].filter(Boolean).map(esc).join(DOT);
  const src = safeUrl(e.source_url);
  const who = e.credit || CREDIT[e.source] || e.source;
  const credit = who ? (src
    ? 'via <a href="' + esc(src) + '" target="_blank" rel="noopener">' + esc(who) + '</a>'
    : 'via ' + esc(who)) : '';
  return '<div class="card live-ev rw">' +
    '<div class="ev-t">' + esc(String(e.tag || e.category || 'Event').replace(PICT, '')) + '</div>' +
    '<h3 class="ev-n">' + (src ? '<a href="' + esc(src) + '" target="_blank" rel="noopener">' + esc(e.title) + '</a>' : esc(e.title)) + '</h3>' +
    '<p class="ev-w">' + where + (where ? DOT : '') + esc(timeLabel(e)) + '</p>' +
    (e.price ? '<p class="ev-p">' + esc(e.price) + '</p>' : '') +
    (credit ? '<p class="ev-c">' + credit + '</p>' : '') +
    '</div>';
}

// Day-grouped list, as the events page shows it (data-group="day"). Returns inner HTML.
export function renderGrouped(events, opts) {
  const now = opts.now, limit = opts.limit || 400, when = opts.when || '';
  const today = dayKey(now);
  let from = '', to = '';
  if (when) { const r = rangeFor(when, now); from = r[0]; to = r[1]; }
  const lastDay = events.length ? eventDay(events[events.length - 1]) : '';
  const list = events.filter((e) => {
    if (from && endDay(e) < from) return false;
    if (to && eventDay(e) > to) return false;
    return true;
  }).slice(0, limit);
  if (!list.length) {
    const msg = when
      ? 'Nothing is listed for ' + (from === to ? dlh(from, now) : dlh(from, now) + ' – ' + dlh(to, now)) + ' yet.' +
        (lastDay && from > lastDay ? ' Our calendar currently runs through ' + dlh(lastDay, now) + '.' : '') +
        ' For holiday strolls and parades with confirmed dates, see our <a href="/guides/cape-cod-holiday-events-2026/">holiday events guide</a>.'
      : 'No upcoming events are listed right now — check back soon, or open the app for tonight\'s picks.';
    return '<p>' + msg + '</p>';
  }
  const floor = from && from > today ? from : today;
  const groupDay = (e) => { const k = eventDay(e); return (k < floor && endDay(e) >= floor) ? floor : k; };
  let html = '', cur = '';
  if ((!from || from <= today) && (!to || to >= today) && groupDay(list[0]) > today) {
    html += '<section class="section"><h2 class="section-title">' + dlh(today, now) + '</h2>' +
      '<p>Nothing is listed for today. Next up: ' + esc(dayLabel(groupDay(list[0]), now).replace(/^Tomorrow · /, 'tomorrow, ')) + '.</p></section>';
  }
  for (const e of list) {
    const k = groupDay(e);
    if (k !== cur) {
      if (cur) html += '</div></section>';
      cur = k;
      html += '<section class="section"><h2 class="section-title">' + dlh(k, now) + '</h2><div class="grid-3 rws">';
    }
    html += card(e);
  }
  return html + '</div></section>';
}
