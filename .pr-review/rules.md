# Review Quality Standards

## General
- Every finding must include an exact 1–2 line code quote or symbol from the file and name the concrete caller or input trigger that fails.
- Skip hypothetical "what if" edge cases without a real call path or trigger.
- Only `high` or `medium` reproducible issues (bugs, data loss, security, broken callers, risky untested logic) justify `Fix first.`. `low` or advisory notes never block `Ship.`.
- Do not repeat lint, formatting, or test failures already reported by `<ci>`; focus on logic, correctness, and security bugs CI cannot catch.
- Keep numbered findings and the `pr-review-findings` JSON block aligned 1-to-1 using `"n"`.
- On follow-ups, mark a finding `resolved` only after reading the updated code and citing the new file, line, or symbol change in the note.

## app/
- Keep source comments to single-line constraints; put longer explanations in `docs/code-notes/pr-review.md`.
- Never use `haiku` in triage (`app/triage.py`, `app/zen.py`).

## app/frontend/
- Keep frontend scripts valid ES6 without new build steps; verify with `tools/ci/checks.py`.
