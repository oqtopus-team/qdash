import type { ReactElement } from "react";

import { ADMIN_SEARCH_DEFAULTS, adminSearchSchema } from "@/hooks/url-state/useAdminUrlState";
import { renderAtRoute } from "@/test/router";

export function renderAdmin(ui: ReactElement, url = "/admin") {
  return renderAtRoute(ui, {
    url,
    path: "/admin",
    validateSearch: adminSearchSchema,
    searchDefaults: ADMIN_SEARCH_DEFAULTS,
  });
}
