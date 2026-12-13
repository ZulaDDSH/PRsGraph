FROM ghcr.io/actions/actions-runner:2.338.2
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pyflakes python3-coverage git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /state /home/runner/_work && chown runner:runner /state /home/runner/_work
COPY --chown=runner:runner --chmod=755 entrypoint.sh /home/runner/entrypoint.sh
USER runner
ENTRYPOINT ["/home/runner/entrypoint.sh"]
