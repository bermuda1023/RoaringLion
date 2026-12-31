/**
 * ECharts tooltip formatters and Mapbox `setHTML` render the string they are
 * given as HTML. Every value that comes from user or upstream data (programme,
 * layer, cedent, event and storm names, feed text) must pass through
 * `escapeHtml` before it is placed in such a string.
 */

const HTML_ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
};

/** Make a value safe as HTML text or inside a quoted attribute. Null and undefined become ''. */
export function escapeHtml(value: unknown): string {
  if (value == null) return '';
  return String(value).replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch] ?? ch);
}

const CSS_COLOR = /^(#[0-9a-f]{3,8}|[a-z]{1,32}|(rgb|hsl)a?\([0-9.,%\s/]{1,64}\))$/i;

/**
 * Return `value` only when it is a plain CSS colour (hex, a colour name, or
 * rgb()/hsl()). Anything else gives `fallback`, so data placed in a `style`
 * attribute cannot add other CSS such as `url(...)`.
 */
export function safeCssColor(value: unknown, fallback: string): string {
  return typeof value === 'string' && CSS_COLOR.test(value.trim()) ? value.trim() : fallback;
}
