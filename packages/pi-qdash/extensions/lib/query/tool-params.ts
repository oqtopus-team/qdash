/** Parameter schema fragments shared by the QDash tools. */

import { Type } from "typebox";

import { CONFIG_PATH_DESCRIPTION, PROFILE_DESCRIPTION } from "../connection/connection.js";

export const connectionParams = {
  profile: Type.Optional(Type.String({ description: PROFILE_DESCRIPTION })),
  configPath: Type.Optional(Type.String({ description: CONFIG_PATH_DESCRIPTION })),
  useEnv: Type.Optional(Type.Boolean({ description: "Force QDASH_* environment variables instead of a profile." })),
};

export const paginationParams = {
  limit: Type.Optional(Type.Number()),
  skip: Type.Optional(Type.Number()),
  offset: Type.Optional(Type.Number()),
};

export const chipScopedParams = {
  chipId: Type.Optional(Type.String({ description: "Chip ID. Defaults to the active/default chip when omitted." })),
};
