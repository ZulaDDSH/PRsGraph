import base64
import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import appauth
import pr_review as pr
import blocking
import board
import checklist
import review_comments
import review_threads
from test_board import Hub
from test_pr_review import Base

KEYS = {}
TMP = {}


def openssl(*args, data=None):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True, timeout=60).stdout


def setUpModule():
    if not shutil.which("openssl"):
        raise unittest.SkipTest("openssl is needed to make a throwaway key and to verify signatures")
    TMP["dir"] = Path(tempfile.mkdtemp(prefix="appauth-test-"))
    pkcs8 = TMP["dir"] / "k8.pem"
    openssl("genrsa", "-out", str(pkcs8), "2048")
    KEYS["pkcs8"] = pkcs8.read_text()
    KEYS["pkcs1"] = openssl("rsa", "-in", str(pkcs8), "-traditional").decode()
    (TMP["dir"] / "pub.pem").write_bytes(openssl("rsa", "-in", str(pkcs8), "-pubout"))


def tearDownModule():
    shutil.rmtree(TMP.get("dir", ""), ignore_errors=True)


def verified(token):
    head, body, sig = token.split(".")
    pad = lambda part: base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    (TMP["dir"] / "sig.bin").write_bytes(pad(sig))
    run = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(TMP["dir"] / "pub.pem"), "-signature", str(TMP["dir"] / "sig.bin")],
                         input=(head + "." + body).encode(), capture_output=True, timeout=60)
    return run.returncode == 0


def jwt_parts(token):
    pad = lambda part: base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    head, body, _ = token.split(".")
    return json.loads(pad(head)), json.loads(pad(body))


class Resp(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(json.dumps(body).encode() if not isinstance(body, bytes) else body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code):
    return urllib.error.HTTPError(url, code, "x", {}, None)


class GitHub:
    """A stub of urlopen that answers the app endpoints and records every request as (method, path, bearer)."""

    def __init__(self, installs=None, slug="reviewer-app", expires="2026-11-25T12:00:00Z"):
        self.calls, self.minted, self.installs, self.slug, self.expires = [], 0, installs if installs is not None else {"o": 777}, slug, expires
        self.refuse = set()
        self.on_api = lambda req, bearer: Resp({"ok": True})

    def __call__(self, req, timeout=0):
        path = req.full_url[len("https://api.github.com"):]
        bearer = req.get_header("Authorization").split(" ", 1)[1]
        self.calls.append((req.get_method(), path, bearer))
        if path.startswith("/repos/") and path.endswith("/installation"):
            parts = path.split("/")
            repo, owner = f"{parts[2]}/{parts[3]}", parts[2]
            if repo in self.installs:
                iid = self.installs[repo]
            elif owner in self.installs:
                iid = self.installs[owner]
            else:
                raise http_error(req.full_url, 404)
            if iid is None:
                raise http_error(req.full_url, 404)
            return Resp({"id": iid})
        if path.endswith("/access_tokens"):
            self.minted += 1
            return Resp({"token": f"ghs_minted{self.minted:02d}" + "x" * 30, "expires_at": self.expires})
        if path == "/app":
            return Resp({"slug": self.slug})
        if bearer in self.refuse:
            raise http_error(req.full_url, 401)
        return self.on_api(req, bearer)

    def api_calls(self):
        return [c for c in self.calls if not c[1].startswith("/app") and not c[1].endswith("/installation")]


NOW = 1_795_000_000.0


class AppBase(Base):
    def setUp(self):
        super().setUp()
        self.secrets = {"github-token": "ghp_personal" + "p" * 30, "github-app-id": "1236702", "github-app-key": KEYS["pkcs1"]}
        self.gh = GitHub()
        self.clock = [NOW]
        for state in (appauth.TOKENS, appauth.INSTALLS, appauth.APP, pr.BOT, pr.ETAGS):
            state.clear()
        for p in (mock.patch.object(pr, "read_secret", lambda name: self.secrets.get(name, "").strip()), mock.patch.object(pr, "REPOS", ["o/a", "o/b"]),
                  mock.patch.object(pr.urllib.request, "urlopen", self.gh), mock.patch.object(appauth.time, "time", lambda: self.clock[0]),
                  mock.patch.object(pr.pacing, "reserved", lambda *a: False)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: [s.clear() for s in (appauth.TOKENS, appauth.INSTALLS, appauth.APP, pr.BOT, pr.ETAGS)])
        pr.BLOCK.update(until=0.0, graphql=0.0)

    def bearers(self):
        return [c[2] for c in self.gh.api_calls()]


class Jwt(AppBase):
    def test_structure_and_signature_for_both_key_formats(self):
        for name in ("pkcs1", "pkcs8"):
            self.secrets["github-app-key"] = KEYS[name]
            token = appauth.jwt(NOW)
            head, body = jwt_parts(token)
            self.assertEqual(head, {"alg": "RS256", "typ": "JWT"})
            self.assertEqual(body, {"iat": int(NOW) - 60, "exp": int(NOW) + 480, "iss": "1236702"})
            self.assertLessEqual(body["exp"] - body["iat"], 9 * 60)
            self.assertTrue(verified(token), name)

    def test_a_tampered_token_does_not_verify(self):
        head, body, sig = appauth.jwt(NOW).split(".")
        self.assertFalse(verified(".".join([head, body[:-2] + ("AA" if not body.endswith("AA") else "BB"), sig])))

    def test_a_bad_key_is_refused_without_echoing_it(self):
        self.secrets["github-app-key"] = "-----" + "BEGIN RSA PRIVATE KEY-----\nSECRETBITS123456\n-----END RSA PRIVATE KEY-----"
        with self.assertRaises(appauth.AppAuthError) as raised:
            appauth.jwt(NOW)
        self.assertNotIn("SECRETBITS", str(raised.exception))
        self.secrets["github-app-key"] = "not a key SECRETBITS123456"
        with self.assertRaises(appauth.AppAuthError) as raised:
            appauth.jwt(NOW)
        self.assertNotIn("SECRETBITS", str(raised.exception))


class InstallationTokens(AppBase):
    def test_api_uses_the_installation_token_and_mints_it_once(self):
        self.assertEqual(json.loads(pr.gh("/repos/o/a/pulls/1")), {"ok": True})
        pr.ETAGS.clear()
        pr.gh("/repos/o/a/pulls/2")
        self.assertEqual(self.bearers(), ["ghs_minted01" + "x" * 30] * 2)
        self.assertEqual(self.gh.minted, 1)
        mint = next(c for c in self.gh.calls if c[1].endswith("/access_tokens"))
        self.assertEqual((mint[0], mint[1]), ("POST", "/app/installations/777/access_tokens"))
        self.assertTrue(verified(mint[2]))

    def test_cached_until_five_minutes_before_expiry_then_refreshed(self):
        self.gh.expires = "2026-11-25T12:00:00Z"
        expires = appauth.expiry(self.gh.expires)
        self.clock[0] = expires - 3600
        first = appauth.token("o/a")
        self.clock[0] = expires - 301
        self.assertEqual(appauth.token("o/a"), first)
        self.clock[0] = expires - 299
        second = appauth.token("o/a")
        self.assertNotEqual(second, first)
        self.assertEqual(self.gh.minted, 2)

    def test_a_401_drops_the_token_and_retries_once_with_a_new_one(self):
        self.gh.refuse.add("ghs_minted01" + "x" * 30)
        self.assertEqual(json.loads(pr.gh("/repos/o/a/pulls/1")), {"ok": True})
        self.assertEqual(self.bearers(), ["ghs_minted01" + "x" * 30, "ghs_minted02" + "x" * 30])

    def test_a_second_401_is_raised_not_retried_forever(self):
        self.gh.on_api = lambda req, bearer: (_ for _ in ()).throw(http_error(req.full_url, 401))
        with self.assertRaises(urllib.error.HTTPError) as raised:
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(raised.exception.code, 401)
        self.assertEqual(len(self.gh.api_calls()), 2)
        self.assertEqual(self.gh.minted, 2)

    def test_a_personal_token_401_is_not_retried(self):
        for name in ("github-app-id", "github-app-key"):
            self.secrets.pop(name)
        self.gh.on_api = lambda req, bearer: (_ for _ in ()).throw(http_error(req.full_url, 401))
        with self.assertRaises(urllib.error.HTTPError):
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(len(self.gh.calls), 1)

    def test_concurrent_callers_mint_one_token(self):
        import threading
        out = []
        threads = [threading.Thread(target=lambda: out.append(appauth.token("o/a"))) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(set(out)), 1)
        self.assertEqual(self.gh.minted, 1)

    def test_graphql_uses_the_installation_token_of_the_repository_owner(self):
        self.gh.installs["p"] = 888
        self.gh.on_api = lambda req, bearer: Resp({"data": {"x": 1}})
        self.assertEqual(pr.gh_graphql("query { x }", {"owner": "p", "name": "z"}), {"x": 1})
        self.assertIn(("POST", "/app/installations/888/access_tokens"), [(c[0], c[1]) for c in self.gh.calls])
        self.assertEqual(self.gh.api_calls()[0][:2], ("POST", "/graphql"))

    def test_checkout_uses_the_installation_token(self):
        seen = {}

        def run(cmd, cwd, env, guard, **kw):
            seen["header"] = env["GIT_CONFIG_VALUE_0"]
            raise subprocess.CalledProcessError(128, cmd)
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(pr, "run_limited", run), contextlib.redirect_stdout(io.StringIO()):
            pr.checkout("o/a", 7)
        self.assertEqual(seen["header"], "Authorization: basic " + base64.b64encode(b"x-access-token:ghs_minted01" + b"x" * 30).decode())


class Discovery(AppBase):
    def test_installation_is_found_per_repo_with_the_jwt_and_cached(self):
        self.gh.installs.update(p=888)
        pr.gh("/repos/o/a/pulls/1")
        pr.gh("/repos/o/a/pulls/2")
        pr.gh("/repos/o/b/pulls/1")
        pr.gh("/repos/p/z/pulls/1")
        found = [c for c in self.gh.calls if c[1].endswith("/installation")]
        self.assertEqual([c[1] for c in found], ["/repos/o/a/installation", "/repos/o/b/installation", "/repos/p/z/installation"])
        self.assertTrue(all(verified(c[2]) for c in found))
        self.assertEqual(self.gh.minted, 2)

    def test_partial_repo_install_does_not_break_other_repos_in_same_org(self):
        self.gh.installs = {"o/a": 777}
        pr.gh("/repos/o/a/pulls/1")
        pr.gh("/repos/o/b/pulls/1")
        self.assertEqual(self.bearers(), ["ghs_minted01" + "x" * 30, self.secrets["github-token"]])
        appauth.INSTALLS.clear()
        self.gh.calls.clear()
        pr.gh("/repos/o/b/pulls/2")
        pr.gh("/repos/o/a/pulls/2")
        self.assertEqual(self.bearers(), [self.secrets["github-token"], "ghs_minted01" + "x" * 30])

    def test_positive_installation_cache_expires_after_ttl(self):
        self.assertEqual(appauth.installation_id("o/a"), "777")
        self.clock[0] += appauth.INSTALLED_SECONDS - 1
        self.assertEqual(appauth.installation_id("o/a"), "777")
        self.assertEqual(len([c for c in self.gh.calls if c[1].endswith("/installation")]), 1)
        self.clock[0] += 2
        self.gh.installs["o"] = 999
        self.assertEqual(appauth.installation_id("o/a"), "999")
        self.assertEqual(len([c for c in self.gh.calls if c[1].endswith("/installation")]), 2)

    def test_a_configured_installation_id_skips_discovery(self):
        self.secrets["github-app-installation-id"] = "4242"
        pr.gh("/repos/o/a/pulls/1")
        self.assertEqual([c[1] for c in self.gh.calls if "installation" in c[1]], ["/app/installations/4242/access_tokens"])

    def test_a_configured_installation_id_is_not_used_for_another_owner(self):
        self.secrets["github-app-installation-id"] = "4242"
        self.gh.installs = {"o/a": 777, "zzz": 999}
        self.assertEqual(appauth.installation_id("zzz/a"), "999")
        self.assertEqual(appauth.installation_id("O/c"), "4242")
        self.assertEqual(appauth.installation_id(""), "4242")
        with mock.patch.object(pr, "REPOS", ["o/a", "zzz/a"]):
            self.assertEqual(appauth.installation_id("o/a"), "777")

    def test_an_owner_without_the_app_uses_the_personal_token_and_is_not_asked_again_at_once(self):
        pr.gh("/repos/zzz/a/pulls/1")
        pr.ETAGS.clear()
        pr.gh("/repos/zzz/a/pulls/2")
        self.assertEqual(self.bearers(), [self.secrets["github-token"]] * 2)
        self.assertEqual(len([c for c in self.gh.calls if c[1].endswith("/installation")]), 1)
        self.clock[0] += appauth.NOT_INSTALLED_SECONDS + 1
        pr.gh("/repos/zzz/a/pulls/3")
        self.assertEqual(len([c for c in self.gh.calls if c[1].endswith("/installation")]), 2)

    def test_not_installed_and_no_personal_token_says_so(self):
        self.secrets.pop("github-token")
        with self.assertRaises(pr.Missing):
            pr.gh("/repos/zzz/a/pulls/1")


class Fallback(AppBase):
    def test_without_the_app_files_the_personal_token_is_used_exactly_as_before(self):
        for name in ("github-app-id", "github-app-key"):
            self.secrets.pop(name)
        pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(self.gh.calls, [("GET", "/repos/o/a/pulls/1", self.secrets["github-token"])])
        self.assertEqual(appauth.identity(), "token")

    def test_the_id_alone_does_not_switch_it_on(self):
        self.secrets.pop("github-app-key")
        self.assertFalse(appauth.enabled())
        pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(self.bearers(), [self.secrets["github-token"]])

    def test_no_credentials_at_all_is_missing(self):
        for name in list(self.secrets):
            self.secrets.pop(name)
        with self.assertRaises(pr.Missing):
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(appauth.identity(), "none")

    def test_github_counts_as_configured_with_only_the_app(self):
        self.secrets.pop("github-token")
        self.assertTrue(pr.configured()["github"])


class QuotaIdentity(AppBase):
    def limited_for(self, limited_bearer):
        def respond(req, bearer):
            if limited_bearer(bearer):
                headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(self.clock[0] + 600))}
                raise urllib.error.HTTPError(req.full_url, 403, "limited", headers, io.BytesIO(b"{}"))
            return Resp({"ok": True})
        self.gh.on_api = respond

    def test_app_limit_does_not_block_personal_and_survives_switching_back(self):
        self.limited_for(lambda bearer: bearer != self.secrets["github-token"])
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")
        pr.gh_write("PATCH", "/repos/o/a/issues/comments/1", {}, as_legacy=True)
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(len(self.gh.api_calls()), 2)

    def test_personal_limit_does_not_block_app_and_survives_switching_back(self):
        self.limited_for(lambda bearer: bearer == self.secrets["github-token"])
        with self.assertRaises(pr.RateLimited):
            pr.gh_write("PATCH", "/repos/o/a/issues/comments/1", {}, as_legacy=True)
        pr.gh("/repos/o/a/pulls/1")
        with self.assertRaises(pr.RateLimited):
            pr.gh_write("PATCH", "/repos/o/a/issues/comments/1", {}, as_legacy=True)
        self.assertEqual(len(self.gh.api_calls()), 2)

    def test_separate_installations_keep_their_own_primary_limits(self):
        self.gh.installs["p"] = 888
        self.limited_for(lambda bearer: bearer.startswith("ghs_minted01"))
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")
        pr.gh("/repos/p/b/pulls/1")
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(len(self.gh.api_calls()), 2)

    def test_secondary_limit_also_blocks_the_other_credential(self):
        def respond(req, bearer):
            raise urllib.error.HTTPError(req.full_url, 429, "limited", {"Retry-After": "120"}, io.BytesIO(b"{}"))
        self.gh.on_api = respond
        with self.assertRaises(pr.RateLimited):
            pr.gh_write("PATCH", "/repos/o/a/issues/comments/1", {}, as_legacy=True)
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(len(self.gh.calls), 1)

    def test_quota_readings_remain_separate_for_app_and_personal(self):
        def respond(req, bearer):
            remaining = "50" if bearer == self.secrets["github-token"] else "4900"
            return Resp({"ok": True}, {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": remaining,
                                      "X-RateLimit-Reset": str(int(self.clock[0] + 600)), "X-RateLimit-Resource": "core"})
        self.gh.on_api = respond
        pr.gh("/repos/o/a/pulls/1")
        pr.gh_write("PATCH", "/repos/o/a/issues/comments/1", {}, as_legacy=True)
        entries = {ident: pr.quota_for("core", ident)["remaining"] for ident, resource in pr.QUOTAS if resource == "core"}
        self.assertEqual(sorted(entries.values()), [50, 4900])
        self.assertTrue(any(key.startswith("app:1236702:777") for key in entries))
        self.assertNotIn(self.secrets["github-token"], str(entries))

    def test_changing_app_id_does_not_reuse_the_previous_app_token_or_limit(self):
        self.limited_for(lambda bearer: bearer.startswith("ghs_minted01"))
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")
        self.secrets["github-app-id"] = "999999"
        pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(self.gh.minted, 2)
        self.assertTrue(self.bearers()[-1].startswith("ghs_minted02"))
        self.secrets["github-app-id"] = "1236702"
        with self.assertRaises(pr.RateLimited):
            pr.gh("/repos/o/a/pulls/1")

    def test_configuration_change_during_auth_fails_without_sending_the_api_request(self):
        original = appauth.token
        def changed(repo, app_id=None, expected_installation=None):
            self.secrets["github-app-id"] = "999999"
            return original(repo, app_id, expected_installation)
        with mock.patch.object(appauth, "token", side_effect=changed), self.assertRaises(appauth.AppAuthError):
            pr.gh("/repos/o/a/pulls/1")
        self.assertEqual(self.gh.api_calls(), [])


class Login(AppBase):
    def test_the_bot_login_comes_from_the_app_not_from_user(self):
        self.assertEqual(pr.bot_login(), "reviewer-app[bot]")
        self.assertEqual([c[1] for c in self.gh.calls], ["/app"])
        self.assertTrue(verified(self.gh.calls[0][2]))

    def test_the_personal_login_without_the_app_is_still_read_from_user(self):
        for name in ("github-app-id", "github-app-key"):
            self.secrets.pop(name)
        self.gh.on_api = lambda req, bearer: Resp({"login": "Nomad"})
        self.assertEqual(pr.bot_login(), "nomad")
        self.assertEqual(pr.legacy_login(), "")
        self.assertTrue(pr.is_mine("NOMAD"))
        self.assertFalse(pr.is_mine("someone"))

    def test_personal_identity_tracks_token_changes_and_fails_closed_during_change(self):
        for name in ("github-app-id", "github-app-key"):
            self.secrets.pop(name)
        self.gh.on_api = lambda req, bearer: Resp({"login": "first" if bearer.endswith("p" * 30) else "second"})
        self.assertEqual(pr.bot_login(), "first")
        self.secrets["github-token"] = "ghp_second" + "q" * 30
        self.assertEqual(pr.bot_login(), "second")
        self.assertTrue(pr.is_mine("second"))
        self.secrets["github-token"] = "ghp_third" + "r" * 30
        def change_during_read(req, bearer):
            self.secrets["github-token"] = "ghp_fourth" + "s" * 30
            return Resp({"login": "third"})
        self.gh.on_api = change_during_read
        with self.assertRaisesRegex(RuntimeError, "credentials changed"):
            pr.bot_login()

    def test_app_identity_tracks_app_id_and_legacy_token_changes(self):
        self.assertEqual(pr.bot_login(), "reviewer-app[bot]")
        self.secrets["github-app-id"] = "999999"
        with mock.patch.object(appauth, "as_app", return_value={"slug": "other"}):
            self.assertEqual(pr.bot_login(), "other[bot]")
        self.gh.on_api = lambda req, bearer: Resp({"login": "first" if bearer.endswith("p" * 30) else "second"})
        self.assertEqual(pr.legacy_login(), "first")
        self.secrets["github-token"] = "ghp_second" + "q" * 30
        self.assertEqual(pr.legacy_login(), "second")

    def test_app_and_legacy_identity_lookups_fail_if_credentials_change_mid_read(self):
        def app_changed(path):
            self.secrets["github-app-id"] = "999999"
            return {"slug": "old-app"}
        with mock.patch.object(appauth, "as_app", side_effect=app_changed), self.assertRaisesRegex(appauth.AppAuthError, "configuration changed"):
            pr.bot_login()
        def legacy_changed(*args, **kwargs):
            self.secrets["github-token"] = "ghp_replaced" + "z" * 30
            return b'{"login":"old-account"}'
        with mock.patch.object(pr, "api", side_effect=legacy_changed), self.assertRaisesRegex(RuntimeError, "credentials changed"):
            pr.legacy_login()

    def test_both_the_bot_and_the_old_account_are_mine(self):
        self.secrets["github-legacy-login"] = "@Nomad\n"
        self.assertEqual(pr.legacy_login(), "nomad")
        self.assertTrue(pr.is_mine("Reviewer-App[bot]"))
        self.assertTrue(pr.is_mine("NOMAD"))
        self.assertFalse(pr.is_mine("someone"))
        self.assertFalse(pr.is_mine(""))
        self.assertFalse(pr.is_mine(None))
        self.assertEqual([c[1] for c in self.gh.calls], ["/app"])

    def test_the_old_account_is_read_once_from_the_personal_token(self):
        self.gh.on_api = lambda req, bearer: Resp({"login": "Nomad"}) if bearer == self.secrets["github-token"] else Resp({}, {})
        self.assertTrue(pr.is_mine("nomad"))
        self.assertTrue(pr.is_mine("nomad"))
        users = [c for c in self.gh.calls if c[1] == "/user"]
        self.assertEqual([c[2] for c in users], [self.secrets["github-token"]])

    def test_no_old_account_when_there_is_no_personal_token_and_no_file(self):
        self.secrets.pop("github-token")
        self.assertEqual(pr.legacy_login(), "")
        self.assertFalse(pr.is_mine("nomad"))

    def test_every_own_comment_filter_counts_both_authors(self):
        self.secrets["github-legacy-login"] = "nomad"
        comments = [{"id": 1, "user": {"login": "nomad"}, "body": pr.MARKER + "\n_Commit `abcdef1`_", "html_url": "u1"},
                    {"id": 2, "user": {"login": "reviewer-app[bot]"}, "body": pr.MARKER + "\n_Commit `abcdef2`_", "html_url": "u2"},
                    {"id": 3, "user": {"login": "someone"}, "body": pr.MARKER, "html_url": "u3"}]
        with mock.patch.object(pr, "gh", lambda path, accept="": json.dumps(comments).encode()):
            self.assertEqual([c["id"] for c in review_comments.own_comments("o/a", 1, "sonnet")], [1, 2])
            self.assertEqual([c["login"] for c in review_comments.own_comments("o/a", 1, "sonnet")], ["nomad", "reviewer-app[bot]"])


class LegacyEdits(AppBase):
    def test_as_legacy_always_uses_the_personal_token(self):
        pr.gh_write("PATCH", "/repos/o/a/issues/comments/5", {"body": "x"}, as_legacy=True)
        pr.gh_write("PATCH", "/repos/o/a/issues/comments/6", {"body": "y"})
        self.assertEqual(self.bearers(), [self.secrets["github-token"], "ghs_minted01" + "x" * 30])

    def test_as_legacy_without_a_personal_token_is_missing(self):
        self.secrets.pop("github-token")
        with self.assertRaises(pr.Missing):
            pr.gh_write("PATCH", "/repos/o/a/issues/comments/5", {"body": "x"}, as_legacy=True)

    def test_legacy_kw_only_for_the_old_account(self):
        self.secrets["github-legacy-login"] = "nomad"
        self.assertEqual(pr.legacy_kw("Nomad"), {"as_legacy": True})
        self.assertEqual(pr.legacy_kw("reviewer-app[bot]"), {})
        self.assertEqual(pr.legacy_kw(None), {})

    def test_an_edit_in_place_of_an_old_comment_uses_the_personal_token(self):
        self.secrets["github-legacy-login"] = "nomad"
        writes = []

        def gh_write(method, path, payload, **kw):
            writes.append((method, path, kw))
            return b'{"html_url": "u"}'
        for author, expected in (("nomad", {"as_legacy": True}), ("reviewer-app[bot]", {})):
            comments = [{"id": 5, "user": {"login": author}, "body": pr.MARKER + "\n_Commit `abcdef1`_", "html_url": "u"}]
            writes.clear()
            with mock.patch.object(pr, "gh", lambda path, accept="": json.dumps(comments).encode()), mock.patch.object(pr, "gh_write", gh_write), \
                    mock.patch.object(pr, "load_settings", lambda: {"edit_comment_in_place": True}):
                review_comments.push("o/a", 1, "b" * 40, "sonnet", lambda ctx: "new body")
            self.assertEqual(writes, [("PATCH", "/repos/o/a/issues/comments/5", expected)])

    def test_the_checklist_update_of_an_old_comment_uses_the_personal_token(self):
        self.secrets["github-legacy-login"] = "nomad"
        writes = []
        rows = [{"id": 5, "login": "nomad", "body": "old", "sha": "a", "url": ""}, {"id": 6, "login": "reviewer-app[bot]", "body": "old", "sha": "b", "url": ""}]
        with mock.patch.object(checklist.review_comments, "own_comments", lambda *a: rows), mock.patch.object(checklist.findings, "load", lambda *a: {}), \
                mock.patch.object(checklist, "retick", lambda body, model, store: "new"), \
                mock.patch.object(pr, "gh_write", lambda m, p, d, **kw: writes.append((p, kw)) or b"{}"):
            self.assertTrue(checklist.sync("o/a", 1, "sonnet"))
        self.assertEqual(writes, [("/repos/o/a/issues/comments/5", {"as_legacy": True}), ("/repos/o/a/issues/comments/6", {})])


class NoSecrets(AppBase):
    def test_errors_and_logs_never_hold_the_key_the_jwt_or_a_token(self):
        out = io.StringIO()
        raised = []
        self.gh.on_api = lambda req, bearer: Resp({"ok": 1})
        original = self.gh.__call__

        def failing(req, timeout=0):
            if req.full_url.endswith("/access_tokens"):
                raise http_error(req.full_url, 401)
            return original(req, timeout)
        with mock.patch.object(pr.urllib.request, "urlopen", failing), contextlib.redirect_stdout(out):
            for call in (lambda: pr.gh("/repos/o/a/pulls/1"), lambda: appauth.token("o/a"), appauth.describe):
                try:
                    raised.append(str(call()))
                except appauth.AppAuthError as exc:
                    raised.append(str(exc))
        body = "".join(line for line in KEYS["pkcs1"].splitlines() if "-----" not in line)
        text = "\n".join(raised) + out.getvalue()
        self.assertIn("HTTP 401", text)
        for forbidden in (body[:40], appauth.jwt(NOW).split(".")[2][:20], self.secrets["github-token"]):
            self.assertNotIn(forbidden, text)

    def test_status_and_description_hold_no_secret(self):
        self.secrets["github-app-installation-id"] = "4242"
        info = json.dumps(appauth.status()) + appauth.describe()
        self.assertEqual(appauth.identity(), "app:1236702")
        self.assertIn("reviewer-app", info)
        self.assertIn("4242", info)
        for forbidden in (KEYS["pkcs1"].splitlines()[1], self.secrets["github-token"], "ghs_"):
            self.assertNotIn(forbidden, info)

    def test_describe_names_the_credentials_in_use(self):
        self.assertEqual(appauth.describe(), "app reviewer-app (installation 777)")
        self.gh.installs.clear()
        appauth.INSTALLS.clear()
        self.assertIn("not installed on o", appauth.describe())
        for name in ("github-app-id", "github-app-key"):
            self.secrets.pop(name)
        self.assertEqual(appauth.describe(), "personal token")

    def test_the_key_and_installation_tokens_are_scrubbed_and_flagged(self):
        token = appauth.token("o/a")
        values = pr.secret_values()
        self.assertTrue(KEYS["pkcs1"].strip() in values)
        self.assertTrue(token in values)
        self.assertTrue(pr.leaks_secret("review text " + token))
        self.assertTrue(pr.leaks_secret(KEYS["pkcs1"]))
        self.assertTrue(pr.leaks_secret("".join(KEYS["pkcs1"].splitlines()[1:-1])))
        self.assertTrue(pr.leaks_secret("a key line: " + KEYS["pkcs1"].strip().splitlines()[2]))

    def test_the_self_check_route_answers_without_secrets(self):
        status, body = pr.GET_ROUTES["/review/api/github-identity"]("")
        self.assertEqual(status, 200)
        self.assertEqual(body["identity"], "app:1236702")
        self.assertEqual(body["bot"], "reviewer-app[bot]")
        self.assertEqual(body["installations"], {"o": "777"})
        self.assertIn("/review/api/github-identity", pr.OWNER_READS)


class OtherCallers(AppBase):
    def setUp(self):
        super().setUp()
        self.secrets["github-legacy-login"] = "nomad"

    def test_threads_by_either_author_are_the_bots_and_replies_by_people_stay_replies(self):
        mark = "<!-- pr-review-suggestion:review:A:" + "a" * 12 + " -->"
        items = [{"id": 1, "path": "a.py", "line": 3, "user": {"login": "nomad"}, "body": "old " + mark},
                 {"id": 2, "path": "a.py", "line": 4, "user": {"login": "reviewer-app[bot]"}, "body": "new " + mark},
                 {"id": 3, "in_reply_to_id": 1, "user": {"login": "dev"}, "body": "ok"},
                 {"id": 4, "in_reply_to_id": 1, "user": {"login": "nomad"}, "body": "x <!-- pr-review-thread-closed:A:F1 -->"}]
        with mock.patch.object(pr, "gh", lambda path, accept="": json.dumps(items).encode()):
            found = review_threads.threads("o/a", 1)
            talk = review_threads.conversation("o/a", 1)
        self.assertEqual([(t["id"], t["login"], t["closed"], [r["user"] for r in t["replies"]]) for t in found],
                         [(1, "nomad", True, ["dev"]), (2, "reviewer-app[bot]", False, [])])
        self.assertEqual([c["user"] for c in talk], ["dev"])

    def test_the_old_accounts_plain_comments_are_a_persons_and_its_marked_ones_are_not(self):
        items = [{"user": {"login": "nomad"}, "body": "mine"}, {"user": {"login": "nomad"}, "body": "<!-- pr-review:board -->\nold board"},
                 {"user": {"login": "dev"}, "body": "theirs"}]
        def gh(path, accept=""):
            if "/collaborators/" in path:
                return json.dumps({"permission": "write"}).encode()
            return json.dumps(items if "/issues/" in path else []).encode()
        with mock.patch.object(pr, "gh", gh):
            self.assertEqual([(c["user"], c["body"]) for c in blocking.comments("o/a", 1)], [("nomad", "mine"), ("dev", "theirs")])

    def test_clearing_old_inline_suggestions_deletes_the_old_accounts_with_its_token(self):
        items = [{"id": 1, "user": {"login": "nomad"}, "body": "MARK"}, {"id": 2, "user": {"login": "reviewer-app[bot]"}, "body": "MARK"},
                 {"id": 3, "user": {"login": "dev"}, "body": "MARK"}]
        deleted = []
        with mock.patch.object(pr, "gh", lambda path, accept="": json.dumps(items).encode()),                 mock.patch.object(pr, "gh_write", lambda m, path, payload, **kw: deleted.append((path, kw)) or b""):
            pr.clear_suggestions("o/a", 1, pr.suggestion_ids("o/a", 1, "MARK"))
        self.assertEqual(deleted, [("/repos/o/a/pulls/comments/1", {"as_legacy": True}), ("/repos/o/a/pulls/comments/2", {})])


class KwHub(Hub):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.kw = []

    def gh_write(self, method, path, payload, **kw):
        self.kw.append((method, path, kw))
        return super().gh_write(method, path, payload)


class BoardAfterTheSwitch(AppBase):
    def setUp(self):
        super().setUp()
        self.secrets["github-legacy-login"] = "nomad"

    def old_review(self, cid, letter, login):
        return {"id": cid, "login": login, "body": f"<!-- pr-review:{letter} -->\n### Automated review (reviewer {letter})\n_Commit `abcdef1`_\n\nFix first. One."}

    def test_old_comments_of_the_old_account_are_removed_with_its_token_and_the_old_board_edited_with_it(self):
        gate_note = {"id": 3, "login": "nomad", "body": pr.gate.MARKER + "\nThis pull request was marked ready for review while:\n\n- CI is failing"}
        hub = KwHub([self.old_review(1, "A", "nomad"), self.old_review(2, "B", "reviewer-app[bot]"), gate_note])
        with mock.patch.object(pr, "gh", hub.gh), mock.patch.object(pr, "gh_write", hub.gh_write):
            board.publish("o/a", 1)
            self.assertEqual(sorted((m, p.rsplit("/", 1)[1], kw) for m, p, kw in hub.kw if m == "DELETE"),
                             [("DELETE", "1", {"as_legacy": True}), ("DELETE", "2", {}), ("DELETE", "3", {"as_legacy": True})])
            hub.kw.clear()
            hub.comments[0]["login"] = "nomad"
            hub.comments[0]["body"] += "\nchanged"
            board.publish("o/a", 1)
        self.assertEqual([(m, kw) for m, p, kw in hub.kw if p.endswith("/" + str(hub.comments[0]["id"]))], [("PATCH", {"as_legacy": True})])


if __name__ == "__main__":
    unittest.main()


class GraphqlRefusedForTheApp(AppBase):
    REFUSED = {"data": None, "errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}]}

    def test_a_graphql_call_the_app_may_not_make_is_retried_with_the_personal_token(self):
        self.gh.on_api = lambda req, bearer: Resp(self.REFUSED if bearer.startswith("ghs_") else {"data": {"ok": True}})
        out = json.loads(pr.gh_write("POST", "/graphql", {"query": "mutation { x }", "variables": {"id": "N"}}))
        self.assertEqual(out, {"data": {"ok": True}})
        self.assertEqual(self.bearers(), ["ghs_minted01" + "x" * 30, self.secrets["github-token"]])

    def test_without_a_personal_token_the_refusal_is_returned(self):
        self.secrets.pop("github-token")
        self.gh.on_api = lambda req, bearer: Resp(self.REFUSED)
        out = json.loads(pr.gh_write("POST", "/graphql", {"query": "mutation { x }", "variables": {"id": "N"}}))
        self.assertEqual(out["errors"][0]["type"], "FORBIDDEN")
        self.assertEqual(len(self.bearers()), 1)

    def test_a_refusal_for_the_personal_token_is_not_retried(self):
        self.gh.on_api = lambda req, bearer: Resp(self.REFUSED)
        pr.gh_write("POST", "/graphql", {"query": "mutation { x }", "variables": {"id": "N"}})
        self.assertEqual(len(self.bearers()), 2)
