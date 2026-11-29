export function showUpdate(status, dismissed) {
  return Boolean(status?.update_available && status?.latest && status?.release_url && status.latest !== dismissed);
}
// A dismissed notice is remembered by the version it was about, so the
// next version shows it again. `key` names which notice.
export function readDismissed(storage, key = 'cookdex.dismissedUpdate') {
  try { return storage.getItem(key) || ''; } catch { return ''; }
}
export function dismissUpdate(storage, version, key = 'cookdex.dismissedUpdate') {
  try { storage.setItem(key, version); } catch { /* session dismissal still works */ }
  return version;
}

// The note that Mealie is outside the tested range, dismissed per Mealie version.
export const VERSION_NOTE_KEY = 'cookdex.dismissedMealieVersionNote';
export function showVersionNote(status, dismissed) {
  return Boolean(status?.ok && status.version_note && status.version && status.version !== dismissed);
}

export function updateStorage() {
  try { return window.localStorage; } catch { return null; }
}
