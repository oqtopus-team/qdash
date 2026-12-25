#!/bin/sh
# Entry point of the caddy service image (ui/Dockerfile). Writes the deployment settings
# the UI reads at startup to runtime-config.js beside the built UI (/srv, or
# QDASH_STATIC_ROOT), then runs Caddy, so one image serves every deployment. The settings come from the container environment:
#   ENV            environment badge; empty shows none
#   DEFAULT_THEME  theme before the user picks one (NEXT_PUBLIC_DEFAULT_THEME also accepted)
#   TIMEZONE       display timezone; empty keeps the UI default
#   API_URL        API base URL in the browser; default /api, the path Caddy proxies
set -eu

# Exported for the Caddyfile, which reads the same two variables.
export QDASH_STATIC_ROOT="${QDASH_STATIC_ROOT:-/srv}"
export QDASH_RUNTIME_CONFIG_DIR="${QDASH_RUNTIME_CONFIG_DIR:-$QDASH_STATIC_ROOT}"

# awk reads the values from its environment, so no shell quoting reaches the output.
RUNTIME_ENV="${ENV:-}" \
	RUNTIME_DEFAULT_THEME="${DEFAULT_THEME:-${NEXT_PUBLIC_DEFAULT_THEME:-light}}" \
	RUNTIME_TIMEZONE="${TIMEZONE:-}" \
	RUNTIME_API_URL="${API_URL:-/api}" \
	awk '
	# A JSON string literal: backslash and quote escaped, control characters as \u00XX.
	function json(value,    out, i, c) {
		out = ""
		for (i = 1; i <= length(value); i++) {
			c = substr(value, i, 1)
			if (c == "\\" || c == "\"") out = out "\\" c
			else if (c in control) out = out sprintf("\\u%04x", control[c])
			else out = out c
		}
		return "\"" out "\""
	}
	BEGIN {
		for (i = 1; i < 32; i++) control[sprintf("%c", i)] = i
		printf "window.__QDASH_CONFIG__ = {\"env\":%s,\"defaultTheme\":%s,\"apiUrl\":%s,\"timezone\":%s};\n",
			json(ENVIRON["RUNTIME_ENV"]),
			json(ENVIRON["RUNTIME_DEFAULT_THEME"]),
			json(ENVIRON["RUNTIME_API_URL"]),
			json(ENVIRON["RUNTIME_TIMEZONE"])
	}' >"$QDASH_RUNTIME_CONFIG_DIR/runtime-config.js.tmp"
mv "$QDASH_RUNTIME_CONFIG_DIR/runtime-config.js.tmp" "$QDASH_RUNTIME_CONFIG_DIR/runtime-config.js"

exec caddy run --config /etc/caddy/Caddyfile --adapter caddyfile
