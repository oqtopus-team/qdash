// Write .zst and .gz sidecars next to compressible build assets, which Caddy's
// `file_server { precompressed zstd gzip }` serves instead of compressing on each request.
// Runs under Bun in the ui/Dockerfile builder stage: bun scripts/precompress-assets.mjs dist/assets
import { readdir, readFile, writeFile } from "node:fs/promises";
import { extname, join, resolve } from "node:path";

// Fonts other than TTF, images and other binary formats are already compressed.
const COMPRESSIBLE = new Set([
  ".css",
  ".html",
  ".js",
  ".json",
  ".map",
  ".mjs",
  ".svg",
  ".ttf",
  ".txt",
  ".wasm",
]);
// Below this size, the encoding headers outweigh what compression saves.
const MIN_BYTES = 1024;

async function* compressibleFiles(directory) {
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) {
      yield* compressibleFiles(path);
    } else if (entry.isFile() && COMPRESSIBLE.has(extname(entry.name).toLowerCase())) {
      yield path;
    }
  }
}

const directory = process.argv[2];
if (!directory || process.argv.length > 3) {
  throw new Error("usage: bun scripts/precompress-assets.mjs <directory>");
}

let written = 0;
for await (const path of compressibleFiles(resolve(directory))) {
  const source = await readFile(path);
  if (source.byteLength < MIN_BYTES) continue;
  // Bun's gzip header carries no file name or time, so a build writes the same bytes.
  const sidecars = [
    [".zst", Bun.zstdCompressSync(source, { level: 19 })],
    [".gz", Bun.gzipSync(source, { level: 9 })],
  ];
  for (const [suffix, compressed] of sidecars) {
    // Caddy serves a sidecar whenever it exists, so skip one that saves nothing.
    if (compressed.byteLength >= source.byteLength) continue;
    await writeFile(path + suffix, compressed);
    written += 1;
  }
}
console.log(`precompress-assets: wrote ${written} sidecar files under ${directory}`);
