const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

test('browser events identify clicks without sending labels, values, or document contents', () => {
  const listeners = {}, requests = [], timers = [];
  const button = {id:'', tagName:'BUTTON', textContent:'Try again', disabled:false,
    value:'SECRET DOCUMENT', contains: x => x === button,
    closest: () => button,
    getAttribute: key => key === 'hx-post' ? '/batch/flow/123/draft/preview?private=secret' : null};
  const document = {hidden:false, querySelectorAll: () => [button],
    addEventListener: (name, fn) => listeners[name] = fn};
  const window = {customsJourneyLabels: {'Try again': 'flow.draft_refresh_retry'},
    addEventListener: (name, fn) => listeners[name] = fn};
  const context = {window, document, location:{origin:'http://beta.example',pathname:'/batch/flow',href:'http://beta.example/batch/flow'},
    // Deliberately omit randomUUID to exercise insecure-context support.
    crypto:{getRandomValues: value => webcrypto.getRandomValues(value)}, Uint8Array, URL, Date,
    fetch: (url, options) => { requests.push({url, options}); return Promise.resolve({status:204}); },
    setInterval: fn => timers.push(fn)};
  vm.runInNewContext(fs.readFileSync('app/assets/journey.js','utf8'), context);
  listeners.click({target:button});
  const request = {detail:{elt:button,headers:{}}};
  listeners['htmx:configRequest'](request);
  timers[0]();
  const events = JSON.parse(requests[0].options.body);
  const click = events.find(e => e.kind === 'click');
  assert.equal(click.control, 'flow.draft_refresh_retry');
  assert.equal(click.target_path, '/batch/flow/123/draft/preview');
  assert.equal(click.action_id, request.detail.headers['X-Journey-Action']);
  assert.match(click.action_id, /^[a-f0-9]{32}$/);
  assert.ok(!requests[0].options.body.includes('SECRET DOCUMENT'));
  assert.ok(!requests[0].options.body.includes('Try again'));
  assert.ok(!requests[0].options.body.includes('private=secret'));
  button.textContent = 'Private supplier name';
  listeners.click({target:button});
  timers[0]();
  assert.equal(JSON.parse(requests[1].options.body)[0].control, '');
  assert.ok(!requests[1].options.body.includes('Private supplier'));
});
