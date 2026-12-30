import os
import sys
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from google.auth import crypt, jwt
from google.auth.crypt import es
from streamlit.testing.v1 import AppTest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../app"))
sys.path.append(APP_DIR)

from helpers import identity

AUDIENCE = "/projects/1234567890/locations/europe-west1/services/event-validator-ui"


def make_key():
    private = ec.generate_private_key(ec.SECP256R1())
    private_pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())
    public_pem = private.public_key().public_bytes(serialization.Encoding.PEM,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
    return private_pem, public_pem.decode()


PRIVATE, PUBLIC = make_key()
OTHER_PRIVATE, _ = make_key()


def make_token(private=PRIVATE, kid="k1", **changes):
    now = int(time.time())
    claims = {"iss": identity.IAP_ISSUER, "aud": AUDIENCE, "iat": now - 10, "exp": now + 600,
              "email": "Anna@Example.com", "sub": "accounts.google.com:42", "hd": "example.com"}
    claims.update(changes)
    claims = {k: v for k, v in claims.items() if v is not None}
    signer = es.EsSigner.from_string(private, key_id=kid)
    return jwt.encode(signer, claims).decode()


class Fetcher:
    def __init__(self, keys=None):
        self.keys = {"k1": PUBLIC} if keys is None else keys
        self.calls = 0
        self.fail = False

    def __call__(self):
        self.calls += 1
        if self.fail:
            raise OSError("no network")
        return dict(self.keys)


class Base(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.fetch = Fetcher()
        self.keys = identity.KeyCache(self.fetch, clock=lambda: self.now)
        self._patch(identity, "_key_cache", new=self.keys)
        env = patch.dict(os.environ, {"IAP_AUDIENCE": AUDIENCE})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("K_SERVICE", None)
        os.environ.pop("LOCAL_DEV_USER", None)

    def _patch(self, target, name, **kwargs):
        p = patch.object(target, name, **kwargs)
        mock = p.start()
        self.addCleanup(p.stop)
        return mock


class VerifyTests(Base):
    def rejected(self, token, audience=AUDIENCE):
        with self.assertRaises(identity.IdentityError) as caught:
            identity.verify_token(token, audience)
        self.assertNotIn(token[:20], str(caught.exception))

    def test_valid_token(self):
        who = identity.verify_token(make_token(), AUDIENCE)
        self.assertEqual(who, identity.Identity("anna@example.com", "accounts.google.com:42",
                                                "example.com", "iap"))

    def test_without_hd(self):
        self.assertIsNone(identity.verify_token(make_token(hd=None), AUDIENCE).hd)

    def test_rejections(self):
        now = int(time.time())
        cases = {
            "other key": make_token(private=OTHER_PRIVATE),
            "wrong aud": make_token(aud="/projects/1/locations/r/services/other"),
            "no aud": make_token(aud=None),
            "wrong iss": make_token(iss="https://accounts.google.com"),
            "expired": make_token(iat=now - 700, exp=now - 100),
            "no exp": make_token(exp=None),
            "from the future": make_token(iat=now + 300),
            "unknown kid": make_token(kid="k2"),
            "no kid": make_token(kid=None),
            "no email": make_token(email=None),
            "no sub": make_token(sub=None),
            "identity platform": make_token(email="securetoken.google.com/p:anna@example.com"),
            "garbage": "not-a-token-at-all-but-long-enough",
            "bad segments": "aaaa.bbbb.cccc",
        }
        for label, token in cases.items():
            with self.subTest(label), redirect_stdout(StringIO()):
                self.rejected(token)

    def test_rs256_and_none_algorithms_are_refused(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
        self.rejected(jwt.encode(crypt.RSASigner.from_string(pem, key_id="k1"), {}).decode())
        token = make_token()
        unsigned = "eyJhbGciOiJub25lIiwia2lkIjoiazEifQ." + token.split(".")[1] + "."
        self.rejected(unsigned)

    def test_empty_audience_is_refused(self):
        self.rejected(make_token(), audience="")


class KeyCacheTests(Base):
    def test_ttl_and_unknown_kid_throttle(self):
        self.keys.get("k1")
        self.keys.get("k1")
        self.assertEqual(self.fetch.calls, 1)
        for _ in range(3):
            with self.assertRaises(identity.IdentityError):
                self.keys.get("k2")
        self.assertEqual(self.fetch.calls, 2)
        self.fetch.keys["k2"] = PUBLIC  # rotation is picked up a minute later
        self.now += 61
        self.keys.get("k2")
        self.assertEqual(self.fetch.calls, 3)
        self.now += identity.KEYS_TTL_SECONDS
        self.keys.get("k1")
        self.assertEqual(self.fetch.calls, 4)

    def test_download_errors(self):
        with redirect_stdout(StringIO()):
            self.keys.get("k1")
            self.fetch.fail = True
            with self.assertRaises(identity.IdentityError):
                self.keys.get("k2")  # forced refresh fails
            self.keys.get("k1")      # the valid cache still serves
            self.now += identity.KEYS_TTL_SECONDS
            self.keys.get("k1")      # expired and no download: the cached key goes on serving
            with self.assertRaises(identity.IdentityError):
                self.keys.get("k2")

    def test_no_keys_no_identity(self):
        self.fetch.keys = {}
        with redirect_stdout(StringIO()), self.assertRaises(identity.IdentityError):
            self.keys.get("k1")


class SessionTests(Base):
    def setUp(self):
        super().setUp()
        self.headers = {}
        self.state = {}
        fake = self._patch(identity, "st")
        fake.context.headers = self.headers
        fake.session_state = self.state
        out = redirect_stdout(StringIO())
        self.log = out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def test_forged_email_header_is_ignored(self):
        self.headers["x-goog-authenticated-user-email"] = "accounts.google.com:boss@example.com"
        self.assertIsNone(identity.current_identity())
        self.assertEqual(identity.identity_problem(), "The request has no IAP token.")
        self.headers[identity.IAP_HEADER] = make_token()
        self.assertEqual(identity.current_identity().email, "anna@example.com")

    def test_same_token_is_not_verified_again(self):
        self.headers[identity.IAP_HEADER] = make_token()
        first = identity.current_identity()
        with patch.object(identity, "verify_token", side_effect=AssertionError("verified again")):
            self.assertEqual(identity.current_identity(), first)
        # Even after `exp`: the WebSocket was authenticated when it was opened.
        with patch("google.auth.jwt._helpers.utcnow", side_effect=AssertionError):
            self.assertEqual(identity.current_identity(), first)

    def test_failures_are_not_cached(self):
        self.headers[identity.IAP_HEADER] = make_token(kid="k2")
        self.assertIsNone(identity.current_identity())
        self.assertNotIn(identity._SESSION_TOKEN, self.state)

    def test_the_token_is_not_logged_or_stored(self):
        token = make_token(aud="/wrong")
        self.headers[identity.IAP_HEADER] = token
        identity.current_identity()
        self.headers[identity.IAP_HEADER] = good = make_token()
        identity.current_identity()
        self.assertNotIn(token.split(".")[1], self.log.getvalue())
        self.assertNotIn(good, repr(self.state))

    def test_another_person_on_reconnect_clears_the_session(self):
        with patch("helpers.workspace.reset_session_caches") as caches, \
                patch("helpers.workspace.clear_builder_state") as draft:
            self.headers[identity.IAP_HEADER] = make_token()
            identity.current_identity()
            self.headers[identity.IAP_HEADER] = make_token(exp=int(time.time()) + 500)
            identity.current_identity()
            caches.assert_not_called()
            self.headers[identity.IAP_HEADER] = make_token(email="bob@example.com")
            self.assertEqual(identity.current_identity().email, "bob@example.com")
            caches.assert_called_once()
            draft.assert_called_once()

    def test_dev_identity_only_locally(self):
        os.environ["LOCAL_DEV_USER"] = "Dev@Example.com"
        os.environ["IAP_AUDIENCE"] = ""
        self.assertEqual(identity.current_identity(),
                         identity.Identity("dev@example.com", "local-dev", None, "local-dev"))
        os.environ["K_SERVICE"] = "event-validator-ui"
        self.assertIsNone(identity.current_identity())
        self.assertIn("ignored on Cloud Run", self.log.getvalue())
        os.environ.pop("K_SERVICE")
        os.environ["IAP_AUDIENCE"] = AUDIENCE
        self.assertIsNone(identity.current_identity())  # an audience means real IAP


def _screen_script():
    import streamlit as st
    from helpers import identity
    identity.render_unconfirmed_screen()
    identity.render_dev_identity_banner(identity.current_identity())
    st.stop()


class ScreenTests(Base):
    def run_screen(self):
        with redirect_stdout(StringIO()):
            at = AppTest.from_function(_screen_script).run()
        self.assertFalse(at.exception)
        return " ".join(m.value for m in at.markdown)

    def test_confirm_who_you_are(self):
        shown = self.run_screen()
        self.assertIn("We could not confirm who you are.", shown)
        self.assertIn("Reload the page.", shown)

    def test_incomplete_installation(self):
        os.environ["IAP_AUDIENCE"] = ""
        os.environ["K_SERVICE"] = "event-validator-ui"
        self.assertIn("IAP_AUDIENCE", self.run_screen())


if __name__ == "__main__":
    unittest.main()
