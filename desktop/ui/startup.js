/* Bundled startup UI. All scientific work stays in the Python service. */
const heading = document.querySelector('#heading');
const message = document.querySelector('#message');
const detail = document.querySelector('#detail');
const activity = document.querySelector('#activity');
const retry = document.querySelector('#retry');
const invoke = (command) => window.__TAURI_INTERNALS__.invoke(command);
async function refresh() {
  try {
    const state = await invoke('desktop_status');
    const failed = state.phase === 'failed';
    heading.textContent = state.phase === 'closing' ? 'Closing Explorer safely…' : failed ? 'Explorer could not start' : 'Opening your workspace…';
    message.textContent = state.phase === 'closing'
      ? 'Finishing active imports and stopping background work. Keep the app open until this completes.'
      : failed ? (state.error || 'The telemetry service stopped. Try again to reopen your workspace.')
      : 'Starting the bundled telemetry service. No terminal or separate installation is needed.';
    detail.textContent = failed && state.log_path ? `Diagnostic log: ${state.log_path}` : '';
    retry.hidden = !failed;
    activity.hidden = failed;
  } catch {
    heading.textContent = 'Opening TAS Explorer…';
    message.textContent = 'The desktop application is starting.';
  }
}
retry.addEventListener('click', async () => {
  retry.disabled = true;
  try { await invoke('desktop_retry'); } catch (error) { message.textContent = String(error); }
  finally { retry.disabled = false; }
});
void refresh();
setInterval(refresh, 500);
