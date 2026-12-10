// Shared helper for the trigger-* scheduled functions: fire workflow_dispatch on a
// GitHub Actions workflow in zemiai/totallycapecod. GitHub throttles `schedule:` cron
// on this repo, so Netlify's scheduler starts the data jobs on time instead.
// Needs the Netlify env var GH_DISPATCH_TOKEN (fine-grained PAT, this repo only,
// Actions: read & write). Without it the functions no-op quietly.
const REPO = 'zemiai/totallycapecod';

async function dispatch(workflow, tag) {
  const token = process.env.GH_DISPATCH_TOKEN;
  if (!token) {
    console.log(`[${tag}] GH_DISPATCH_TOKEN not set — skipping (no-op).`);
    return { statusCode: 200, body: 'no token configured; skipped' };
  }
  try {
    const res = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/dispatches`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'totallycapecod-scheduler',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ref: 'main' }),
    });
    if (res.status === 204) {
      console.log(`[${tag}] dispatched ${workflow} ✓`);
      return { statusCode: 200, body: 'dispatched' };
    }
    const text = await res.text().catch(() => '');
    console.error(`[${tag}] dispatch failed: ${res.status} ${text}`);
    return { statusCode: 200, body: `dispatch returned ${res.status}` };
  } catch (e) {
    console.error(`[${tag}] error:`, e.message);
    return { statusCode: 200, body: 'error (logged)' };
  }
}

module.exports = { dispatch };
