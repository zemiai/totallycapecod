/**
 * Netlify Scheduled Function: start the conditions pipeline (update-conditions.yml) on time.
 * GitHub ran its 4-a-day cron about once a day in Dec 2026, so the home page showed
 * yesterday's tides. Schedule is in netlify.toml. Needs GH_DISPATCH_TOKEN.
 */
const { dispatch } = require('./lib/dispatch');
exports.handler = async () => dispatch('update-conditions.yml', 'trigger-conditions');
