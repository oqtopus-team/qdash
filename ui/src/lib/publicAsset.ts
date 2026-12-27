/**
 * URL of a file in `public/`. The static demo is served from a subdirectory, so the path starts
 * from the base Vite was built with instead of the root of the site.
 */
export function publicAssetUrl(name: string): string {
  return `${import.meta.env.BASE_URL}${name}`;
}
