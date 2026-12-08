# Caddy with QDash's routes built in, so a deployment from prebuilt images does not
# need the Caddyfile on the host. Build from the repository root:
#   docker build -f config/caddy/Dockerfile .
# Keep the base image aligned with the caddy service in compose.yaml.
FROM caddy:2.10.2-alpine
COPY config/caddy/Caddyfile /etc/caddy/Caddyfile
