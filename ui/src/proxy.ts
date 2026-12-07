import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

export function proxy(request: NextRequest) {
  const token = request.cookies.get("access_token");
  const isLoginPage = request.nextUrl.pathname === "/login";
  const isApiRoute =
    request.nextUrl.pathname.startsWith("/api/") || request.nextUrl.pathname === "/api";

  if (isApiRoute) {
    return NextResponse.next();
  }

  // The login page is public; a signed-in user goes to the same landing page as "/".
  if (isLoginPage) {
    return token ? NextResponse.redirect(new URL("/home", request.url)) : NextResponse.next();
  }

  if (!token) {
    return NextResponse.redirect(new URL("/login", request.url));
  }

  return NextResponse.next();
}

// Specify paths that require authentication
export const config = {
  matcher: [
    /*
     * Apply proxy to the following paths:
     * - All paths (/:path*)
     * - Root path (/)
     * Exclude: _next/static, _next/image, favicon, static files (images, etc.)
     */
    "/((?!_next/static|_next/image|favicon.ico|.*\\.png$|.*\\.svg$|.*\\.jpg$|.*\\.jpeg$|.*\\.gif$|.*\\.ico$).*)",
  ],
};
