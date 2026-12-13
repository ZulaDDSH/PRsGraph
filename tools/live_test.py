"""Run one real review inside the container without posting it to GitHub, in a throwaway data folder.

  docker exec -i pr-review python - owner/repo 123 [sonnet|opus|haiku] [low|medium|high] < tools/live_test.py

The review, its findings and its checkout are written to a temporary folder under DATA_DIR that is deleted when the run ends (a killed run
leaves /work/.live-test-*; delete it). The server's own data is not read or changed, so a review the server is running for the same pull
request and model is not disturbed. The test runs with default settings and without the server's notes and lessons, and it does not show
up in the server's job list or History.
"""
import json
import os
import shutil
import sys
import tempfile
import time

work = tempfile.mkdtemp(prefix=".live-test-", dir=os.environ.get("DATA_DIR", "/work"))
os.environ["DATA_DIR"] = work
os.environ.pop("CHECKOUT_DIR", None)
sys.path.insert(0, "/app")
import pr_review as pr

try:
    repo, number = sys.argv[1], int(sys.argv[2])
    model = sys.argv[3] if len(sys.argv) > 3 else "sonnet"
    effort = sys.argv[4] if len(sys.argv) > 4 else "medium"
    sha = json.loads(pr.gh(f"/repos/{repo}/pulls/{number}"))["head"]["sha"]
    t = time.time()
    sha = pr.run_job(repo, number, sha, model, effort) or sha
    r = pr.load_review(repo, number, sha, model)
    print("data folder (deleted afterwards)", work)
    print("seconds", int(time.time() - t), "verified", r["verified"], "repo_access", r["repo_access"])
    print("---- DRAFT ----")
    print(r["draft"])
    print("---- FINAL ----")
    print(r["text"])
finally:
    shutil.rmtree(work, ignore_errors=True)
