# Bounded disk storage for checkouts

Full source reviews require a dedicated bounded disk filesystem mounted at
`/checkouts` in the container. Without it, the service leaves existing checkout
storage untouched and reviews the diff only. The review records that limitation.
An ordinary Docker named volume is not a filesystem quota and is rejected.

Full source reviews also require reviewer isolation (README, "Reviewer isolation").
This override does not enable it. Under the default `REVIEW_ISOLATION=auto`, a
service without working isolation makes no checkout, reviews the diff only, does
not run the fix check or the explanation check, and logs the reason. Apply and
verify isolation before or together with this override.

Use an existing, separately provisioned ext4 or XFS filesystem reserved exclusively
for disposable review checkouts. Its filesystem capacity must be no greater than
`CHECKOUT_CAPACITY_BYTES` (default 6,000,000,000 bytes). This is a ceiling on the
filesystem's total addressable data blocks, not a free-space threshold or a
per-directory project quota. Provisioning, formatting, resizing, and migration are
operator responsibilities; no provisioning commands are supplied or run by the
service. Do not select a filesystem containing other data. Startup removes its
checkout contents, except ext4's `lost+found` directory.

Before switching an existing deployment:

1. Record the current Compose project name and volume names; retain the existing
   `pr-review-work`, `pr-review-home`, and `pr-review-checkouts` volumes. Do not use
   `docker compose down -v`, prune volumes, or copy service data into checkout storage.
2. Have the storage administrator provide the mounted filesystem root, owned and
   writable by UID/GID 10001. The filesystem must be a fixed-size disk allocation;
   reserve backing space as well if using thin provisioning. A subdirectory bind,
   Btrfs subvolume, network filesystem, tmpfs, or project quota is not supported.
   Keep it mounted before starting Docker and configure host startup ordering.
3. Set `CHECKOUT_DISK_PATH` to that absolute host mount point. Set
   `CHECKOUT_CAPACITY_BYTES` to the approved maximum capacity in bytes. The existing
   per-checkout 2 GB source / 4 GB working limit, 6 GB aggregate logical-size guard,
   and 500 MB free-space reserve still apply; changing the filesystem ceiling does
   not raise these review limits.
4. Inspect the merged configuration with
   `docker compose -f docker-compose.yml -f docker-compose.checkout-disk.yml config`.
   Verify that only `/checkouts` changes to the bind source and that `/work` and
   `/home/claude` still refer to the original named volumes. Keep the original
   Compose project name. Preserve any deployment-specific isolation overrides.
5. Stop accepting reviews, let active jobs finish, then recreate the service with
   those same Compose files and project name. The override refuses to create a
   missing host directory. It does not remove the old named checkout volume.
6. Run the read-only verification inside the resulting container:
   `docker compose -f docker-compose.yml -f docker-compose.checkout-disk.yml exec -w /app pr-review python -c "import pr_review as p; p.verify_checkout_storage(p.checkout_root()); print('checkout disk accepted')"`.
   A failure means full source checkout is unavailable; inspect the mount and
   capacity rather than bypassing validation. This command checks storage only:
   also run the isolation check from the README. Verify a subsequent review reports
   checkout coverage. A successful mocked CI test is not deployment acceptance.

To roll back the deployment configuration, use the original Compose files and
project name. The original volumes remain available; an unbounded checkout volume
will continue to produce explicitly diff-only reviews. Old `/work/checkouts`
contents are no longer automatically removed. Inspect and retire old disposable
checkout caches separately after confirming that no running service uses them.

The service verifies Linux mount information, an exact mount of the filesystem
root, ext4/XFS type, device identity, absence of visible aliases or nested mounts,
and `statvfs` total capacity before Git and during its existing polling checks.
The kernel filesystem capacity stops writes even between polls; polling remains
an additional early-stop mechanism. Disk exhaustion produces the existing
diff-only fallback. Mount changes by a privileged host administrator and other
host writers are outside this guarantee. Keep the container unprivileged, without
`CAP_SYS_ADMIN`, Docker socket access, or mount propagation from the container.
The supplied override uses `rprivate`; do not add nested mounts under `/checkouts`.

## Integration acceptance still required

The repository's VPS runner (`deploy/gh-runner/docker-compose.yml`) drops all
capabilities, has no disk devices or Docker socket, and exposes only ordinary
state/work volumes. The Windows image runner in `.github/workflows/test.yml`
supports Docker image tests but has no documented dedicated bounded Linux disk
fixture. Neither configuration establishes a safe, isolated real-filesystem
fixture. CI therefore covers mocked mount/capacity validation; it does not prove
actual filesystem exhaustion or the deployment bind override. Do not add privileged
mount or loop-device operations to these shared runners to simulate that proof.

Before accepting this feature in deployment, an operator must provide a disposable
bounded ext4/XFS test filesystem on an isolated Linux test host, verify the merged
Compose mount and in-container validation above, and demonstrate that writes by
the service UID reach `ENOSPC` at the filesystem limit without consuming unrelated
host storage. The acceptance must also exercise checkout failure and its diff-only
coverage indication, recovery after removing disposable files, and preservation
of the existing service data/home volumes. Filling a production checkout filesystem
is not an acceptance test. No real filesystem exhaustion or production migration
has been performed by this change.
