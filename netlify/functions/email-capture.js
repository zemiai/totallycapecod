/**
 * Netlify Function: Email Capture
 * Stores email leads and optionally forwards to Zapier webhook
 *
 * Usage: POST /.netlify/functions/email-capture
 * Body: { email, source, url, timestamp }
 */

const { openStore } = require('./lib/blobs');

exports.handler = async (event, context) => {
  const headers = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
  };

  if (event.httpMethod === 'OPTIONS') {
    return { statusCode: 200, headers, body: '' };
  }

  if (event.httpMethod !== 'POST') {
    return { statusCode: 405, headers, body: JSON.stringify({ error: 'Method not allowed' }) };
  }

  let body;
  try {
    body = JSON.parse(event.body);
  } catch {
    return { statusCode: 400, headers, body: JSON.stringify({ error: 'Invalid JSON' }) };
  }

  const { email, source, url, timestamp } = body;

  if (!email || !email.includes('@')) {
    return { statusCode: 400, headers, body: JSON.stringify({ error: 'Valid email required' }) };
  }

  // Sanitize
  const cleanEmail = email.toLowerCase().trim();
  const cleanSource = (source || 'unknown').toString().slice(0, 50);

  // Store in Netlify blobs (available on Netlify). New emails only — if this
  // address already signed up, skip the founder ping so repeats don't spam.
  // If storage fails, still ping: that email is then the only record of the signup.
  let isNewLead = true;
  try {
    const store = openStore(event, 'leads');
    if (!store) throw new Error('storage unavailable');
    const already = await store.get(`email:${cleanEmail}`).catch(() => null);
    isNewLead = !already;
    const id = `lead_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    await store.setJSON(id, {
      email: cleanEmail,
      source: cleanSource,
      url: url || '',
      timestamp: timestamp || new Date().toISOString(),
    });
    // Dedupe marker so the same address doesn't re-notify on every submit.
    await store.set(`email:${cleanEmail}`, timestamp || new Date().toISOString());
  } catch (err) {
    isNewLead = true;
    console.error('email-capture: could not save signup:', err && err.message);
  }

  // Ping the founder about a genuinely new signup (Resend, else Zapier).
  if (isNewLead) {
    const { notifyFounder } = require('./lib/notify');
    await notifyFounder({
      subject: `📥 New email signup — ${cleanEmail}`,
      html: `<p><strong>New Totally Cape Cod email signup</strong></p>`
          + `<p>Email: <a href="mailto:${cleanEmail}">${cleanEmail}</a><br>`
          + `Source: ${cleanSource}<br>`
          + `Page: ${(url || '').toString().slice(0, 200)}<br>`
          + `At: ${new Date(timestamp || Date.now()).toLocaleString()}</p>`,
    });
  }

  // Forward to Zapier/Make webhook if configured
  const ZAPIER_WEBHOOK = process.env.ZAPIER_EMAIL_WEBHOOK;
  if (ZAPIER_WEBHOOK) {
    try {
      await fetch(ZAPIER_WEBHOOK, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: cleanEmail, source: cleanSource, url, timestamp }),
      });
    } catch {
      // Zapier failure is non-blocking
    }
  }

  // Forward to Mailchimp/Resend if configured
  const RESEND_API_KEY = process.env.RESEND_API_KEY;
  if (RESEND_API_KEY) {
    try {
      await fetch('https://api.resend.com/emails', {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${RESEND_API_KEY}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          from: 'Totally Cape Cod <info@totallycapecod.com>',
          to: cleanEmail,
          subject: 'Welcome to Totally Cape Cod! 🌊',
          html: `<p>Hey there!</p><p>Thanks for joining <strong>Totally Cape Cod</strong> — Cape Cod beaches, events and eats from Bourne to Provincetown, linked to their sources.</p><p>Here's where to start:</p><ul><li>🏖 <a href="https://totallycapecod.com/beaches.html">The best beaches</a> — with live conditions &amp; water temps</li><li>🦞 <a href="https://totallycapecod.com/eats.html">Where to eat</a> — the lobster rolls and sunset spots worth your time</li><li>🗓 <a href="https://totallycapecod.com/itinerary.html">Build your itinerary</a> — plan a perfect Cape day or week</li></ul><p>📱 <a href="https://totallycapecod.com/app/" style="background:#4A90A4;color:white;padding:12px 24px;border-radius:10px;text-decoration:none;display:inline-block;">Open the free app</a></p><p>We'll send you the occasional update on what's happening around the Cape. See you on the beach!</p>`,
        }),
      });
    } catch {
      // Email send failure is non-blocking
    }
  }

  return {
    statusCode: 200,
    headers,
    body: JSON.stringify({ success: true, message: 'Subscribed!' }),
  };
};
