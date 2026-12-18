/**
 * The product homepage owns only the bare front door.
 * Every other path is a platform route. Legacy hashes such as #optimizer are
 * platform bookmarks too. In-page homepage anchors are allowlisted so a refresh
 * on /#platform is not rewritten into Structuring Studio.
 */
const HOMEPAGE_ANCHORS = new Set([
  'top',
  'story',
  'views',
  'hedge',
  'desk',
  'platform',
  'tour',
  'tour-structuring',
  'tour-portfolio',
  'tour-optimizer',
  'models',
]);

export function isMarketingLocation(loc: { pathname: string; hash: string }): boolean {
  const path = (loc.pathname || '/').replace(/\/+$/, '') || '/';
  if (path !== '/') return false;
  const hash = (loc.hash || '').replace(/^#/, '').trim().toLowerCase();
  if (!hash) return true;
  return HOMEPAGE_ANCHORS.has(hash);
}
