# One-off server scripts

Scripts used once to set up the dashboard on the VPS. They contain no secrets: they read them from `/opt/pr-review-app/secrets` or stdin when run.
Read each one before reusing it, since they assume the author's host (paths under `/opt/pr-review-app`, a Caddy file, an oauth2-proxy env file).

- `setup.sh`: asks for the Claude token and the GitHub token, tests them and stores them in `secrets/`. The repositories to check come from `REPOS` (as in `.env`) or a prompt. It checks the read permissions the dashboard needs; write permissions cannot be tested without changing something, so it lists them for you to confirm.
- `install_github_app.sh`: stores the GitHub App id, private key and optional installation id in `secrets/` (mode 600, uid 10001); see "GitHub App identity" in the README.
- `add_caddy_route.py`: adds the `/review/*` block (with the proxy secret header) to the host Caddyfile.
- `switch_to_github.py`: switches oauth2-proxy from its earlier OIDC provider to the GitHub provider (reads the client secret from stdin).
- `retire_projectmap.py`: stopped the earlier map containers and timers that shared the host.
