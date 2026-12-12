/**
 * The product homepage owns only the bare front door.
 * Every other path is a desk route. Legacy hashes such as #optimizer are
 * desk bookmarks too. In-page homepage anchors are allowlisted so a refresh
 * on /#story is not rewritten into Structuring Studio.
 */
const HOMEPAGE_ANCHORS = new Set(['top', 'story', 'views', 'hedge', 'desk']);

export function isMarketingLocation(loc: { pathname: string; hash: string }): boolean {
  const path = (loc.pathname || '/').replace(/\/+$/, '') || '/';
  if (path !== '/') return false;
  const hash = (loc.hash || '').replace(/^#/, '').trim().toLowerCase();
  if (!hash) return true;
  return HOMEPAGE_ANCHORS.has(hash);
}
