/**
 * Netlify Scheduled Function: start the events pipeline (update-events.yml) on time.
 * GitHub ran its 3-a-day cron 1–2 times a day in Dec 2026. Schedule is in netlify.toml.
 * Needs GH_DISPATCH_TOKEN.
 */
const { dispatch } = require('./lib/dispatch');
exports.handler = async () => dispatch('update-events.yml', 'trigger-events');
