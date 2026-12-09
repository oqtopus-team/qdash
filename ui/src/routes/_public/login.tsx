import { createFileRoute } from "@tanstack/react-router";

import { LoginPageContent } from "@/components/features/auth/LoginPageContent";

export const Route = createFileRoute("/_public/login")({
  component: LoginPageContent,
});
