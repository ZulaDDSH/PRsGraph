FROM python:3.12-slim
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# git: shallow PR checkouts. ripgrep: used by the reviewer's Grep tool. curl: Claude Code installer.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates git ripgrep nodejs npm \
 && DO_NOT_TRACK=1 CODEGRAPH_TELEMETRY=0 npm install -g --no-audit --no-fund @colbymchenry/codegraph@1.6.4 \
 && npm cache clean --force \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --home-dir /opt/claude --create-home --shell /usr/sbin/nologin claude

# Claude Code lands in /opt/claude/.local/bin/claude (the CLAUDE_BIN default in app/pr_review.py). The version is the one in claude-code.version.
COPY --chown=claude:claude claude-code.version /opt/claude/claude-code.version
USER claude
ENV HOME=/opt/claude
RUN version="$(tr -d '[:space:]' < /opt/claude/claude-code.version)" \
 && [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
 && curl -fsSL https://claude.ai/install.sh | bash -s "$version" \
 && [ "$(/opt/claude/.local/bin/claude --version | awk '{print $1}')" = "$version" ]

# Runtime home is a separate, writable volume that holds the Claude login (see README). /checkouts holds the review checkouts, apart from /work.
USER root
RUN mkdir -p /home/claude /work /checkouts && chown claude:claude /home/claude /work /checkouts
USER claude
ENV HOME=/home/claude DISABLE_AUTOUPDATER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY app/ /app/
CMD ["python", "/app/pr_review.py"]
