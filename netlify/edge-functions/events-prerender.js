/**
 * Netlify Edge Function: put the live event listings into the /events HTML.
 *
 * events.html ships with an empty "Loading upcoming events…" box that js/live-events.js
 * fills in the browser, so crawlers that read the raw HTML saw no listings. This fills the
 * same box on the CDN with the current events (data/events.json + data/curated.json from
 * GitHub raw, the same files the browser script reads), so every refresh of the data
 * shows up without a Netlify deploy. The browser script still runs and re-renders the box
 * with date controls and My list buttons.
 *
 * The response is cached on the CDN for 15 minutes per ?date= / ?when= value, so the
 * function runs a few hundred times a day at most. If anything fails, the page is served
 * exactly as before.
 */
import { prepare, renderGrouped } from '../edge-lib/events-render.mjs';

const DATA = 'https://raw.githubusercontent.com/zemiai/totallycapecod/main/data/';
// The events page's list box, still holding its loading message.
const MARKER = /(<div data-live-events[^>]*data-group="day"[^>]*>)\s*<p class="loading-msg">[^<]*<\/p>\s*<\/div>/;

async function getJSON(name) {
  const res = await fetch(DATA + name, { signal: AbortSignal.timeout(3000) });
  if (!res.ok) throw new Error(name + ' ' + res.status);
  return res.json();
}

export default async (request, context) => {
  const page = await context.next();
  if (page.status !== 200 || !(page.headers.get('content-type') || '').includes('text/html')) return page;
  const url = new URL(request.url);
  if (url.searchParams.has('preview')) return page;   // branch previews stay browser-only
  const html = await page.text();
  const plain = () => new Response(html, { status: page.status, headers: page.headers });
  try {
    const m = html.match(MARKER);
    if (!m) return plain();
    const [events, curated] = await Promise.all([getJSON('events.json'), getJSON('curated.json')]);
    let when = url.searchParams.get('date') || url.searchParams.get('when') || '';
    if (!/^(\d{4}-\d{2}-\d{2}|today|weekend|week)$/.test(when)) when = '';
    const limit = parseInt((m[1].match(/data-limit="(\d+)"/) || [])[1] || '400', 10);
    const now = new Date();
    const list = renderGrouped(prepare(events, curated, now), { now, when, limit });
    const out = html.replace(MARKER, (_, open) => open + list + '</div>');
    const headers = new Headers(page.headers);
    headers.delete('content-length');
    headers.delete('etag');
    headers.set('cache-control', 'public, max-age=0, must-revalidate');
    headers.set('netlify-cdn-cache-control', 'public, s-maxage=900, stale-while-revalidate=300');
    headers.set('netlify-vary', 'query=date|when|preview');
    return new Response(out, { status: 200, headers });
  } catch (err) {
    console.error('events-prerender:', err && err.message);
    return plain();
  }
};

export const config = {
  path: ['/events', '/events.html'],
  cache: 'manual',
  onError: 'bypass',
};
