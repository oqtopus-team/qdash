import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "@tanstack/react-router";

import "@/styles/globals.css";
import { rewriteDemoLinks } from "@/lib/demo/demoLinks";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";
import { router } from "@/router";

const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root element");

if (IS_DEMO_MODE) rewriteDemoLinks();

createRoot(root).render(
  <StrictMode>
    <RouterProvider router={router} />
  </StrictMode>,
);
