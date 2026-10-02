/* Beta interaction evidence. No DOM text, field values, filenames or document content. */
(() => {
  if (window.customsJourneyBound) return;
  window.customsJourneyBound = true;
  let queue = [], sequence = 0, lastAction = null;
  const controls = new Set(['flow-export-xml', 'flow-source-review', 'flow-drop-zone',
    'flow-upload-form', 'flow-file-input', 'flow-declaration-date', 'flow-draft-body',
    'flow-modal', 'flow-sheet', 'send-button']);
  const endpoint = '/observability/interaction';
  const selector = 'button,a,input,select,textarea,summary,[role="button"]';
  function actionId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    // getRandomValues also works on the beta VPS when accessed over plain HTTP.
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
  }
  function localPath(raw) {
    try { const u = new URL(raw || location.pathname, location.href);
      return u.origin === location.origin ? u.pathname : ''; } catch (_) { return ''; }
  }
  function record(kind, element, targetPath) {
    const id = actionId();
    const knownLabel = element && (window.customsJourneyLabels || {})[(element.textContent || '').trim()];
    const control = knownLabel || (element && controls.has(element.id) ? element.id : '');
    const index = element ? Math.max(0, Array.from(document.querySelectorAll(selector)).indexOf(element)) : 0;
    queue.push({kind, path: location.pathname, target_path: localPath(targetPath), action_id: id,
      control, element_index: Math.min(index, 10000), sequence: sequence++, disabled: !!(element && element.disabled)});
    if (queue.length > 100) queue.shift();
    return id;
  }
  function flush() {
    if (!queue.length) return;
    const batch = queue.splice(0, 20), body = JSON.stringify(batch);
    // A bounded best-effort channel; a browser event is never proof of a saved action.
    fetch(endpoint, {method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: {'Content-Type': 'application/json'}, body}).catch(() => {});
  }
  document.addEventListener('click', event => {
    const el = event.target.closest && event.target.closest(selector);
    if (!el) return;
    const target = el.closest('[hx-post],[hx-get],[hx-delete],form,a');
    const path = target && (target.getAttribute('hx-post') || target.getAttribute('hx-get') ||
      target.getAttribute('hx-delete') || target.getAttribute('action') || target.getAttribute('href'));
    lastAction = {id: record(el.tagName === 'SUMMARY' ? 'section' : 'click', el, path), time: Date.now(), element: el};
  }, true);
  document.addEventListener('change', event => {
    const el = event.target;
    if (!el.matches('input,select,textarea')) return;
    const target = el.closest('[hx-post],form');
    lastAction = {id: record('change', el, target && (target.getAttribute('hx-post') || target.getAttribute('action'))),
      time: Date.now(), element: el};
  }, true);
  document.addEventListener('submit', event => { record('submit', event.submitter, event.target.getAttribute('action')); }, true);
  document.addEventListener('htmx:configRequest', event => {
    const el = event.detail.elt;
    if (lastAction && Date.now() - lastAction.time < 2000 &&
        (el === lastAction.element || el.contains(lastAction.element))) {
      event.detail.headers['X-Journey-Action'] = lastAction.id;
    }
  });
  document.addEventListener('htmx:pushedIntoHistory', () => record('page'));
  document.addEventListener('htmx:sendError', event => record('network_error', event.detail.elt));
  document.addEventListener('htmx:timeout', event => record('network_error', event.detail.elt));
  window.addEventListener('error', () => record('client_error'));
  window.addEventListener('unhandledrejection', () => record('client_error'));
  document.addEventListener('visibilitychange', () => { record(document.hidden ? 'hidden' : 'visible'); flush(); });
  window.addEventListener('pagehide', flush);
  record('page');
  setInterval(flush, 2000);
})();
