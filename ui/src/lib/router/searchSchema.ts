import { z } from "zod";

// A route's `validateSearch` reads two kinds of input: the string values `parseSearch` keeps from
// the URL, and, while the router builds a navigation, the typed values the schema itself returned.
// Each schema here accepts both, and replaces a missing or malformed value with its default
// instead of failing, so an old or hand-edited link still opens the page.

/**
 * A one-based page number. A URL string is read as `nuqs`'s `parseAsInteger` read it, by its
 * leading digits (`2.5` and `2junk` read as 2, `1e3` as 1); a missing, non-numeric or
 * non-positive value reads as page 1.
 */
export const searchPage = z
  .union([z.number(), z.string().transform((value) => Number.parseInt(value, 10))])
  .pipe(z.number().int().min(1))
  .catch(1);

/** A flag written `true`, in any case. A missing or any other value reads as false. */
export const searchFlag = z
  .union([z.boolean(), z.stringbool({ truthy: ["true"], falsy: ["false"] })])
  .catch(false);
