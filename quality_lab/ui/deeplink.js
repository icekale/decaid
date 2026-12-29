export function parseDeepLink(hash) {
  const params = new URLSearchParams(String(hash || '').replace(/^#/, ''));
  const source = params.get('source');
  const shot = params.get('shot');
  if (!source || !shot) return null;
  return { source, shot, view: params.get('view') === 'report' ? 'report' : 'taste' };
}
