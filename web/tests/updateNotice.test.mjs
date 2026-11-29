import test from 'node:test';
import assert from 'node:assert/strict';
import { showUpdate, readDismissed, dismissUpdate, showVersionNote, VERSION_NOTE_KEY } from '../src/components/updateNoticeState.mjs';
test('update notice dismissal applies only to that version', () => {
  const data = new Map();
  const storage = {getItem: key => data.get(key), setItem: (key, val) => data.set(key, val)};
  const status = {update_available: true, latest: '2026.9.1', release_url: 'https://example.com/release'};
  assert.equal(showUpdate(status, readDismissed(storage)), true);
  dismissUpdate(storage, status.latest);
  assert.equal(showUpdate(status, readDismissed(storage)), false);
  assert.equal(showUpdate({...status, latest: '2026.10.0'}, readDismissed(storage)), true);
  assert.equal(showUpdate(null, ''), false);
  assert.equal(showUpdate({...status, update_available: false}, ''), false);
});

test('the Mealie version note, once dismissed for 3.32, shows again for 3.33', () => {
  const data = new Map();
  const storage = {getItem: key => data.get(key), setItem: (key, val) => data.set(key, val)};
  const status = {ok: true, version: '3.32.0', version_note: 'CookDex is tested with Mealie 3.21 to 3.31.'};
  assert.equal(showVersionNote(status, readDismissed(storage, VERSION_NOTE_KEY)), true);
  dismissUpdate(storage, status.version, VERSION_NOTE_KEY);
  assert.equal(showVersionNote(status, readDismissed(storage, VERSION_NOTE_KEY)), false);
  assert.equal(showVersionNote({...status, version: '3.33.0'}, readDismissed(storage, VERSION_NOTE_KEY)), true);
  // Its own key: dismissing it leaves the update notice alone, and the other way round.
  assert.equal(readDismissed(storage), '');
  assert.equal(showVersionNote({...status, version_note: ''}, ''), false);
  assert.equal(showVersionNote({...status, ok: false}, ''), false);
});
