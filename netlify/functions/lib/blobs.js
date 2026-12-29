/**
 * Open a Netlify Blobs store from a classic `exports.handler` function.
 *
 * Handlers in this style don't get Blobs credentials automatically: Netlify puts
 * them on `event`, and connectLambda(event) must run on every request before
 * getStore(). Without it getStore() throws MissingBlobsEnvironmentError.
 *
 * Returns null (and logs why) when storage can't be opened, e.g. in local dev.
 */
function openStore(event, name) {
  try {
    const { connectLambda, getStore } = require('@netlify/blobs');
    connectLambda(event);
    return getStore(name);
  } catch (err) {
    console.error(`Blobs store "${name}" could not be opened:`, err && err.message);
    return null;
  }
}

module.exports = { openStore };
