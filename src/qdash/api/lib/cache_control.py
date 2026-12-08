"""``Cache-Control`` values for responses that browsers may reuse."""

# A calibration figure or artifact is written once under its execution's directory and is
# addressed by that path, so the same URL always serves the same bytes.
IMMUTABLE_ARTIFACT_CACHE_CONTROL = "private, max-age=86400, immutable"

# Configuration read from the YAML files the API ships with. It is the same for every user
# and changes only on a redeploy, so a browser may reuse it for a few minutes. It stays
# ``private`` because the routes require authentication: a shared cache must not hand it to
# a client that has not signed in.
STATIC_CONFIG_CACHE_CONTROL = "private, max-age=300"
