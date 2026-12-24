/**
 * Read the chip and parameter of a seed-importable params YAML file.
 *
 * Matches `config/{backend}/{chip_id}/params/{param_name}.yaml` for any backend's
 * configuration tree; the API imports from the deployment backend's tree.
 */
export function parseParamsFilePath(path: string): { chipId: string; paramName: string } | null {
  const match = path.match(/^config\/[^/]+\/([^/]+)\/params\/([^/]+)\.ya?ml$/);
  if (match) {
    return { chipId: match[1], paramName: match[2] };
  }
  return null;
}
