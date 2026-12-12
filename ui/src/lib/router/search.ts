/** Search params as the router holds them: every value stays the string it was in the URL. */
export type RouterSearch = Record<string, string | string[]>;

/**
 * Parse a query string into string values; a repeated key keeps all its values.
 *
 * The router's default parser JSON-decodes values (`?id=1` becomes a number, `?q=null` becomes
 * `null`), which would turn a text value into another type before a route's `validateSearch`
 * schema reads it. Values stay strings here, and each schema decides how to read its own fields.
 */
export function parseSearch(searchStr: string): RouterSearch {
  // No prototype: a key such as `constructor` or `__proto__` is an ordinary own entry, never an
  // inherited value or a write to the prototype.
  const search: RouterSearch = Object.create(null);
  for (const [key, value] of new URLSearchParams(searchStr)) {
    const previous = search[key];
    if (previous === undefined) search[key] = value;
    else search[key] = Array.isArray(previous) ? [...previous, value] : [previous, value];
  }
  return search;
}

// Characters that are valid in a query value and read better left as they are.
const READABLE_ESCAPES: Record<string, string> = { "%2C": ",", "%3A": ":", "%2F": "/", "%40": "@" };

/** Serialize search params back into a query string, with a leading `?` when not empty. */
export function stringifySearch(search: Record<string, unknown>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(search)) {
    if (value === undefined || value === null) continue;
    for (const item of Array.isArray(value) ? value : [value]) {
      params.append(key, typeof item === "object" ? JSON.stringify(item) : String(item));
    }
  }
  const query = params.toString().replace(/%(2C|3A|2F|40)/gi, (escape) => {
    return READABLE_ESCAPES[escape.toUpperCase()] ?? escape;
  });
  return query ? `?${query}` : "";
}
