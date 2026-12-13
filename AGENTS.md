# Notes for agents

- To work with the PR review system, Linear and other models from your client, set up its MCP server first: see `docs/mcp-setup.md`. The repo's `.mcp.json` already points Claude Code at it and signs in with the GitHub CLI.
- Read pull request, CI and review state from the MCP server (`review_ready_to_merge`, `review_pr_status`, `review_list_prs`), not by polling GitHub with `gh`. For any other GitHub read (a commit status, workflow runs, and, for owners only, a repository the board does not track) use `github_read`: it runs on the server's GitHub identity, which has its own rate limit. Use `gh` only for what the server cannot do (creating pull requests, merging, pushing).
- Code explanations go in `docs/code-notes/pr-review.md`, anchored to `<file>:<symbol>`; source files keep only one-line constraint comments.
- Run the tests as CI does (`.github/workflows/test.yml`).
