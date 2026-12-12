import { existsSync, readFileSync, statSync } from "node:fs";
import { resolve } from "node:path";

import { parse, stringify } from "yaml";

/**
 * The host-managed configuration override layer.
 *
 * A YAML file in the override directory is deep-merged over the bundled file of
 * the same relative path: mappings merge key by key, and any other value, lists
 * included, replaces the bundled value. Without an override directory, or with
 * an empty one, the bundled text is used unchanged. The API applies the same
 * rules in src/qdash/common/config/paths.py and loader.py; keep the two in step.
 */

export const CONFIG_OVERRIDE_DIR_ENV = "QDASH_CONFIG_OVERRIDE_DIR";
/** The container's bundled configuration directory. */
export const CONTAINER_CONFIG_ROOT = "/app/config";
/** The container's mount point of the override layer. */
export const CONTAINER_CONFIG_OVERRIDE_DIR = "/app/config-override";

/**
 * The override directory, or undefined when there is none.
 *
 * QDASH_CONFIG_OVERRIDE_DIR wins when set and not blank, even when the directory
 * does not exist (its files are then simply absent). Otherwise the container's
 * /app/config-override is used when it exists and `configRoot` is the
 * container's /app/config, so a runtime reading another configuration tree
 * never picks up a stray container override. Mirrors
 * `resolve_config_override_dir`.
 */
export function resolveConfigOverrideDir(
  env: NodeJS.ProcessEnv,
  configRoot: string,
  containerOverrideDir: string = CONTAINER_CONFIG_OVERRIDE_DIR,
): string | undefined {
  const configured = env[CONFIG_OVERRIDE_DIR_ENV]?.trim();
  if (configured) return resolve(configured);
  if (resolve(configRoot) !== CONTAINER_CONFIG_ROOT) return undefined;
  return isDirectory(containerOverrideDir) ? containerOverrideDir : undefined;
}

/** `override` merged over `base`: nested mappings merge, any other value replaces. */
export function deepMerge(
  base: Record<string, unknown>,
  override: Record<string, unknown>,
): Record<string, unknown> {
  const result: Record<string, unknown> = { ...base };
  for (const [key, value] of Object.entries(override)) {
    const current = result[key];
    result[key] = isRecord(current) && isRecord(value) ? deepMerge(current, value) : value;
  }
  return result;
}

/**
 * One YAML document from a bundled text and its override.
 *
 * Without an override, or with an empty one, the bundled text is returned as
 * is. Two mappings are deep-merged and written back as YAML; otherwise the
 * override replaces the bundled document.
 */
export function mergeYamlTexts(
  base: string | undefined,
  override: string | undefined,
): string | undefined {
  if (override === undefined) return base;
  const overrideData: unknown = parse(override);
  if (overrideData === null || overrideData === undefined) return base;
  if (base === undefined) return override;
  const baseData: unknown = parse(base);
  if (!isRecord(baseData) || !isRecord(overrideData)) return override;
  return stringify(deepMerge(baseData, overrideData));
}

/** The text of `path`, or undefined when no path is given or the file does not exist. */
export function readFileIfExists(path: string | undefined): string | undefined {
  return path !== undefined && existsSync(path) ? readFileSync(path, "utf8") : undefined;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isDirectory(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

export function isFile(path: string): boolean {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}
