import argparse
import asyncio
import base64
import hashlib
import json
import logging
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import anyio.to_thread
from starlette.requests import Request
from starlette.testclient import TestClient

from voz_knowledge_mcp import oauth, remote
from voz_knowledge_mcp.oauth import OwnerAuth
from voz_knowledge_mcp.remote import create_app, public_url

URL = "https://voz.test"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
GEMINI = [
    f"https://oauth-redirect{stage}.googleusercontent.com/{kind}/user_bound_custom-mcp-123456789-voz_test"
    for stage in ("", "-sandbox", "-test")
    for kind in "ra"
]
PASSWORD = "mật khẩu đủ dài"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


class RemoteTest(unittest.TestCase):
    """The connector as Claude and a browser reach it: over HTTP, through every layer."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.auth = OwnerAuth(URL, Path(tmp.name))
        self.auth.set_password(PASSWORD)
        self.web = self.start()

    def start(self) -> TestClient:
        """Start the server on the same files, as after a reboot."""
        client = TestClient(create_app(OwnerAuth(URL, self.auth.state_path.parent)), base_url=URL, follow_redirects=False)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def register(self, *callbacks: str) -> Any:
        return self.web.post("/register", json={"redirect_uris": callbacks or [CALLBACK], "client_name": "Claude", "token_endpoint_auth_method": "none"})

    def login_address(self, client_id: str, **extra: str) -> str:
        query = {"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK, "state": "s1"}
        query |= {"code_challenge": CHALLENGE, "code_challenge_method": "S256", "resource": f"{URL}/mcp", **extra}
        return str(self.web.get("/authorize", params=query).headers["location"])

    def enter(self, address: str, password: str, caller: str = "203.0.113.5") -> Any:
        return self.web.post(address, data={"password": password}, headers={"cf-connecting-ip": caller})

    def sign_in(self) -> tuple[str, str, dict[str, Any]]:
        client_id = self.register().json()["client_id"]
        reply = self.enter(self.login_address(client_id), PASSWORD)
        self.assertTrue(reply.headers["location"].startswith(CALLBACK + "?"), reply.text)
        answer = parse_qs(urlsplit(reply.headers["location"]).query)
        self.assertEqual(answer["state"], ["s1"])
        return client_id, answer["code"][0], self.redeem(client_id, answer["code"][0]).json()

    def redeem(self, client_id: str, code: str, verifier: str = VERIFIER) -> Any:
        fields = {"grant_type": "authorization_code", "client_id": client_id, "code": code, "redirect_uri": CALLBACK, "code_verifier": verifier}
        return self.web.post("/token", data=fields)

    def refresh(self, client_id: str, token: str) -> Any:
        return self.web.post("/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": token})

    def ask(self, token: str | None, web: TestClient | None = None, host: str = "voz.test") -> Any:
        body = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}
        headers = {"accept": "application/json, text/event-stream", "host": host}
        if token:
            headers["authorization"] = f"Bearer {token}"
        return (web or self.web).post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": body}, headers=headers)

    def test_nothing_is_served_without_a_token(self):
        for token in (None, "guess"):
            reply = self.ask(token)
            self.assertEqual(reply.status_code, 401)
            self.assertIn(f"{URL}/.well-known/oauth-protected-resource", reply.headers["www-authenticate"])

    def test_signing_in_gives_access_to_the_skills(self):
        _, _, tokens = self.sign_in()
        reply = self.ask(tokens["access_token"])
        self.assertEqual(reply.status_code, 200)
        self.assertIn("io.modelcontextprotocol/skills", reply.text)

    def test_a_restart_keeps_the_sign_in_and_the_disk_never_holds_a_token(self):
        _, _, tokens = self.sign_in()
        self.assertEqual(self.ask(tokens["access_token"], self.start()).status_code, 200)
        files = "".join(path.read_text(encoding="utf-8") for path in self.auth.state_path.parent.iterdir())
        for secret in (tokens["access_token"], tokens["refresh_token"], PASSWORD):
            self.assertNotIn(secret, files)

    def test_only_claude_and_gemini_can_receive_a_sign_in(self):
        google = "https://oauth-redirect.googleusercontent.com"
        for callbacks in (
            ["https://evil.example/cb"],
            [CALLBACK, "https://evil.example/cb"],
            ["https://claude.ai.evil.example/api/mcp/auth_callback"],
            [f"{google}/r/some-project"],  # Any Google developer can own this one.
            [f"{google}/r/user_bound_custom-mcp-1/../../some-project"],
            [f"{google}/r/user_bound_custom-mcp-1?next=x"],
            [f"{google}.evil.example/r/user_bound_custom-mcp-1"],
            [f"{google}:8443/r/user_bound_custom-mcp-1"],
            ["https://oauth-redirectxgoogleusercontent.com/r/user_bound_custom-mcp-1"],
        ):
            with self.subTest(callbacks), self.assertLogs(oauth.logger, "WARNING"):
                self.assertEqual(self.register(*callbacks).json()["error"], "invalid_redirect_uri")

    def test_gemini_can_sign_in_and_use_the_server(self):
        """Gemini registers six callbacks, uses a client secret, and asks for scopes that this server does not have."""
        scope = "voz openid offline_access"
        for registered in ({}, {"scope": scope}):
            with self.subTest(registered):
                client = self.web.post("/register", json={"redirect_uris": GEMINI, "client_name": "Gemini", **registered}).json()
                address = self.login_address(client["client_id"], redirect_uri=GEMINI[0], scope=scope)
                self.assertIn("Gemini muốn dùng", self.web.get(address).text)
                reply = self.enter(address, PASSWORD)
                self.assertTrue(reply.headers["location"].startswith(GEMINI[0] + "?"), reply.text)
                code = parse_qs(urlsplit(reply.headers["location"]).query)["code"][0]
                login = {"client_id": client["client_id"], "client_secret": client["client_secret"]}
                fields = {"grant_type": "authorization_code", "code": code, "redirect_uri": GEMINI[0], "code_verifier": VERIFIER}
                tokens = self.web.post("/token", data=login | fields).json()
                self.assertEqual(self.ask(tokens["access_token"]).status_code, 200)
                renewed = self.web.post("/token", data=login | {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "scope": scope}).json()
                self.assertEqual(self.ask(renewed["access_token"], self.start()).status_code, 200)

    def test_registering_alone_writes_nothing(self):
        self.register()
        self.assertFalse(self.auth.state_path.exists())

    def test_token_for_another_server_is_refused(self):
        self.assertIn("error=invalid_target", self.login_address(self.register().json()["client_id"], resource="https://other.example/mcp"))

    def test_oversized_requests_from_strangers_are_not_kept(self):
        padded = {"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none", "jwks": {"keys": ["x" * 5000]}}
        self.assertEqual(self.web.post("/register", json=padded).json()["error"], "invalid_client_metadata")
        client_id = self.register().json()["client_id"]
        self.assertIn("error=invalid_request", self.login_address(client_id, state="x" * 5000))

    def test_strangers_cannot_push_out_a_sign_in_under_way(self):
        client_id = self.register().json()["client_id"]
        address = self.login_address(client_id)
        for _ in range(300):
            self.login_address(client_id)
            self.register()
        self.assertEqual(self.enter(address, PASSWORD).status_code, 303)
        self.assertIn("/login?", self.login_address(client_id))

    def test_guesses_sent_at_once_are_all_counted(self):
        self.auth.sign_ins["k"] = {"client": cast(Any, None), "params": cast(Any, SimpleNamespace(redirect_uri=CALLBACK)), "expires_at": float("inf")}
        scope = {"type": "http", "method": "POST", "path": "/login", "query_string": b"request=k", "headers": [(b"cf-connecting-ip", b"203.0.113.5")]}

        async def guess_together() -> list[int]:
            waiting, everyone_is_here = [0], asyncio.Event()

            async def receive() -> dict[str, Any]:
                waiting[0] += 1
                if waiting[0] == 10:
                    everyone_is_here.set()
                await everyone_is_here.wait()
                return {"type": "http.request", "body": b"password=sai", "more_body": False}

            return [reply.status_code for reply in await asyncio.gather(*(self.auth.login(Request(scope, receive)) for _ in range(10)))]

        with patch.object(self.auth, "check_password", return_value=False):
            self.assertEqual(sorted(asyncio.run(guess_together())), [403] * oauth.MAX_FAILURES + [429] * (10 - oauth.MAX_FAILURES))

    def test_guesses_do_not_occupy_the_threads_that_run_the_tools(self):
        address = self.login_address(self.register().json()["client_id"])
        with patch.object(anyio.to_thread, "run_sync", wraps=anyio.to_thread.run_sync) as run:
            self.enter(address, "sai")
        self.assertEqual(run.call_args.kwargs["limiter"].total_tokens, 2)

    def test_looking_at_the_login_link_is_not_a_guess(self):
        address = self.login_address(self.register().json()["client_id"])
        for _ in range(oauth.MAX_FAILURES + 1):
            self.assertEqual(self.web.head(address, headers={"cf-connecting-ip": "203.0.113.5"}).status_code, 200)
        self.assertEqual(self.enter(address, PASSWORD).status_code, 303)

    def test_accents_typed_either_way_are_the_same_password(self):
        for form in ("NFC", "NFD"):
            self.assertTrue(self.auth.check_password(unicodedata.normalize(form, PASSWORD)), form)

    def test_a_new_password_cancels_a_sign_in_that_is_under_way(self):
        client_id = self.register().json()["client_id"]
        reply = self.enter(self.login_address(client_id), PASSWORD)
        self.auth.set_password("một mật khẩu khác")
        code = parse_qs(urlsplit(reply.headers["location"]).query)["code"][0]
        self.assertEqual(self.redeem(client_id, code).json()["error"], "invalid_grant")

    def test_wrong_passwords_lock_out_only_their_sender(self):
        address = self.login_address(self.register().json()["client_id"])
        codes = [self.enter(address, "sai", caller).status_code for caller in ["2001:db8::1", "2001:db8::2", "2001:db8::3", "2001:db8::4", "2001:db8::5"]]
        self.assertEqual(codes, [403] * 5)
        self.assertEqual(self.enter(address, PASSWORD, "2001:db8::6").status_code, 429)  # The same /64.
        self.assertEqual(self.enter(address, PASSWORD).status_code, 303)

    def test_a_sign_in_page_works_once_and_expires(self):
        address = self.login_address(self.register().json()["client_id"])
        self.assertEqual(self.web.get(address).status_code, 200)
        with patch.object(oauth, "SIGN_IN_SECONDS", -1):
            expired = self.login_address(self.register().json()["client_id"])
        self.assertEqual(self.enter(expired, PASSWORD).status_code, 400)
        self.assertEqual(self.enter(address, PASSWORD).status_code, 303)
        self.assertEqual(self.enter(address, PASSWORD).status_code, 400)

    def test_a_code_works_once_and_only_with_its_verifier(self):
        client_id, code, _ = self.sign_in()
        self.assertEqual(self.redeem(client_id, code).json()["error"], "invalid_grant")
        reply = self.enter(self.login_address(client_id), PASSWORD)
        code = parse_qs(urlsplit(reply.headers["location"]).query)["code"][0]
        self.assertEqual(self.redeem(client_id, code, "w" * 64).json()["error"], "invalid_grant")

    def test_refreshing_replaces_the_refresh_token_after_a_short_grace(self):
        client_id, _, tokens = self.sign_in()
        renewed = self.refresh(client_id, tokens["refresh_token"]).json()
        self.assertEqual(self.ask(renewed["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(client_id, tokens["refresh_token"]).status_code, 200)
        state = json.loads(self.auth.state_path.read_text(encoding="utf-8"))
        old = state["tokens"][hashlib.sha256(tokens["refresh_token"].encode()).hexdigest()]
        new = state["tokens"][hashlib.sha256(renewed["refresh_token"].encode()).hexdigest()]
        self.assertLess(old["expires_at"] + oauth.REFRESH_SECONDS - 2 * oauth.REFRESH_GRACE_SECONDS, new["expires_at"])

    def test_an_access_token_cannot_refresh_and_a_refresh_token_cannot_read(self):
        client_id, _, tokens = self.sign_in()
        self.assertEqual(self.refresh(client_id, tokens["access_token"]).status_code, 400)
        self.assertEqual(self.ask(tokens["refresh_token"]).status_code, 401)

    def test_disconnecting_and_a_new_password_end_access(self):
        client_id, _, tokens = self.sign_in()
        self.web.post("/revoke", data={"client_id": client_id, "token": tokens["refresh_token"]})
        self.assertEqual(self.ask(tokens["access_token"]).status_code, 401)
        _, _, tokens = self.sign_in()
        self.auth.set_password("một mật khẩu khác")
        self.assertEqual(self.ask(tokens["access_token"]).status_code, 401)

    def test_other_host_names_are_refused(self):
        _, _, tokens = self.sign_in()
        self.assertEqual(self.ask(tokens["access_token"], host="evil.example").status_code, 421)

    def test_the_background_server_writes_its_log(self):
        root = logging.getLogger()
        before, level = root.handlers[:], root.level
        folder = self.auth.state_path.parent
        serve = patch("uvicorn.run", side_effect=lambda *_args, **_options: logging.getLogger("t").info("đang chạy"))
        try:
            with patch.object(remote, "DATA_DIR", folder), patch.object(sys, "argv", ["remote", "--public-url", URL]), serve:
                remote.main()
        finally:
            for handler in root.handlers:
                handler.close()
            root.handlers[:] = before
            root.setLevel(level)
        self.assertIn("đang chạy", (folder / "server.log").read_text(encoding="utf-8"))

    def test_short_passwords_and_unsafe_addresses_are_refused(self):
        with self.assertRaisesRegex(ValueError, "12 characters"):
            self.auth.set_password("ngắn")
        for address in ("http://voz.test", "https://voz.test/mcp", "voz.test"):
            with self.subTest(address), self.assertRaises(argparse.ArgumentTypeError):
                public_url(address)
        self.assertEqual(public_url(URL + "/"), URL)


if __name__ == "__main__":
    unittest.main()
