# Caddy route for the MCP endpoint

`POST /review/mcp` signs in with the caller's own GitHub token (checked by the app against GitHub), so it must not go through oauth2-proxy. It still needs the proxy secret header like every other route, so it only works through Caddy.

Add this block to the site's Caddyfile **above** `handle /review*` (Caddy runs the first `handle` that matches). Use the same secret value the existing `/review*` block sends in `X-Review-Proxy` (the content of `secrets/proxy-secret`); do not commit it.

```
	handle /review/mcp {
		route {
			request_header -X-Auth-Request-Preferred-Username
			request_body {
				max_size 256KiB
			}
			reverse_proxy pr-review:8091 {
				header_up X-Review-Proxy <PROXY_SECRET>
				header_up X-Review-Client {remote_host}
			}
		}
	}
```

- `request_header -X-Auth-Request-Preferred-Username` drops any login header a client sends. The app ignores that header on this route anyway; this keeps it out of the app's way.
- `Authorization` and `Origin` pass through unchanged: the app needs the bearer token, and it compares `Origin` with `Host` (so keep Caddy's default of passing the original `Host`).
- Slow clients: put `servers { timeouts { read_header 10s  read_body 30s  idle 2m } }` (one setting per line) in the global options block, as in `deploy/Caddyfile.example`, and give `handle /review/hook` a `request_body { max_size 5MB }`. Set no write timeout below 120 seconds. These timeouts are global: they apply to every site on that Caddy server, not only this one, so a slow large upload to another site is cut after 30 seconds. If another site takes such uploads, raise `read_body` enough to cover them.
- Per-address sign-in limit: when Caddy accepts only Cloudflare's addresses (the `@not_cf` block in `deploy/Caddyfile.example`), set `MCP_CLIENT_HEADER=CF-Connecting-IP` in `.env`. Without Cloudflare, keep `header_up X-Review-Client {remote_host}` next to `header_up X-Review-Proxy` and set `MCP_CLIENT_HEADER=X-Review-Client`. Never name a header the client controls.
- Director by IP (`DIRECTOR_IPS`), bans by IP and the per-address chat records need `MCP_CLIENT_HEADER` set and that header on both blocks: this one and the dashboard `handle /review*` block (`deploy/Caddyfile.example` has it on both). With `MCP_CLIENT_HEADER` blank the app gets no address behind the proxy (a private socket address is never used), so those checks do nothing. The same holds without a proxy on a LAN or Tailscale: private and 100.64/10 addresses never count, so put the server behind a proxy that sets the header.
- Then `docker exec caddy caddy reload --config /etc/caddy/Caddyfile` (or the equivalent for the server's Caddy container).
- Check: `curl -si -X POST https://review.example.com/review/mcp` answers `401` with `WWW-Authenticate: Bearer realm="pr-review"`; with `-H "Authorization: Bearer $(gh auth token)" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'` it answers `200` with `{"jsonrpc":"2.0","id":1,"result":{}}`. A `GET` answers `405`.
- Behind Cloudflare, a reply that takes longer than about 100 seconds is cut by Cloudflare; the slowest tool (`ask_model`) can take up to 120.
