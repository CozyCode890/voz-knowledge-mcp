"""Sign-in for the remote connector: one owner, one password, tokens for Claude and Gemini only."""

import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path
from typing import TypedDict, TypeVar
from urllib.parse import parse_qs

import anyio
import anyio.to_thread
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

logger = logging.getLogger(__name__)

SCOPE = "voz"
# Gemini adds these to every sign-in. They are accepted so that it can connect, and give access to nothing.
EXTRA_SCOPES = ["openid", "offline_access"]
# Codes are only ever sent here, so nobody can register a client that delivers the owner's sign-in elsewhere.
CLAUDE_CALLBACKS = frozenset({"https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback"})
# Google passes on codes for any developer's project at /r/<project id>. A project id cannot hold "_", so only Gemini's own connectors match.
GEMINI_CALLBACK = re.compile(r"https://oauth-redirect(-sandbox|-test)?\.googleusercontent\.com/[ra]/user_bound_custom-mcp-[A-Za-z0-9_-]+")
MIN_PASSWORD_LENGTH = 12
ACCESS_SECONDS = 24 * 3600
REFRESH_SECONDS = 180 * 24 * 3600
REFRESH_GRACE_SECONDS = 60  # A client that lost the reply to a refresh may repeat it.
SIGN_IN_SECONDS = 10 * 60
CODE_SECONDS = 5 * 60
# Anyone can start a sign-in, so unfinished ones are limited in number and in size.
MAX_PENDING = 5000
MAX_REQUEST_CHARS = 4096
MAX_FAILURES = 5
FAILURE_SECONDS = 15 * 60
MAX_FORM_BYTES = 4096

V = TypeVar("V")


class StoredToken(TypedDict):
    kind: str
    client_id: str
    scopes: list[str]
    expires_at: int
    grant: str  # Shared by every token that came from one sign-in, so they are revoked together.


class State(TypedDict):
    clients: dict[str, dict[str, object]]
    tokens: dict[str, StoredToken]


class SignIn(TypedDict):
    client: OAuthClientInformationFull
    params: AuthorizationParams
    expires_at: float


def _app(callback: object) -> str | None:
    """The app that receives codes at this address, or None if it is not one we know."""
    address = str(callback)
    if address in CLAUDE_CALLBACKS:
        return "Claude"
    return "Gemini" if GEMINI_CALLBACK.fullmatch(address) else None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _scrypt(password: str, salt: bytes) -> bytes:
    # Keyboards differ in how they send Vietnamese accents: as one character or as several.
    return hashlib.scrypt(unicodedata.normalize("NFC", password).encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


def _write_json(path: Path, value: object) -> None:
    """Replace the file in one step, so a crash cannot leave half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _remember(items: "OrderedDict[str, V]", key: str, value: V) -> None:
    items[key] = value
    while len(items) > MAX_PENDING:
        items.popitem(last=False)


class OwnerAuth(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, public_url: str, data_dir: Path) -> None:
        self.public_url = public_url
        self.resource = f"{public_url}/mcp"
        self.password_path = data_dir / "password.json"
        self.state_path = data_dir / "oauth-state.json"
        self.new_clients: OrderedDict[str, OAuthClientInformationFull] = OrderedDict()
        self.sign_ins: OrderedDict[str, SignIn] = OrderedDict()
        self.codes: OrderedDict[str, tuple[AuthorizationCode, OAuthClientInformationFull]] = OrderedDict()
        self.failures: dict[str, list[float]] = {}
        # Each check takes 32 MB. The tools run in the default thread pool, which a flood of guesses must not fill.
        self.password_checks = anyio.CapacityLimiter(2)

    # -- password -------------------------------------------------------------------------------

    def has_password(self) -> bool:
        return self.password_path.exists()

    def set_password(self, password: str) -> None:
        """Store a new password and sign every client out."""
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"The password must have at least {MIN_PASSWORD_LENGTH} characters")
        salt = secrets.token_bytes(16)
        _write_json(self.password_path, {"salt": salt.hex(), "hash": _scrypt(password, salt).hex()})
        self.state_path.unlink(missing_ok=True)

    def check_password(self, password: str) -> bool:
        stored = json.loads(self.password_path.read_text(encoding="utf-8"))
        return hmac.compare_digest(_scrypt(password, bytes.fromhex(stored["salt"])), bytes.fromhex(stored["hash"]))

    # -- state on disk --------------------------------------------------------------------------
    # Read on every use: deleting the file signs everyone out at once, without a restart.

    def _state(self) -> State:
        try:
            state: State = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"clients": {}, "tokens": {}}
        return state

    def _save(self, state: State) -> None:
        now = time.time()
        state["tokens"] = {key: token for key, token in state["tokens"].items() if token["expires_at"] > now}
        in_use = {token["client_id"] for token in state["tokens"].values()}
        state["clients"] = {key: client for key, client in state["clients"].items() if key in in_use}
        _write_json(self.state_path, state)

    def _find(self, token: str, kind: str) -> StoredToken | None:
        found = self._state()["tokens"].get(_digest(token))
        return found if found and found["kind"] == kind and found["expires_at"] > time.time() else None

    def _issue(self, state: State, client: OAuthClientInformationFull, scopes: list[str], grant: str) -> OAuthToken:
        now = int(time.time())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        for token, kind, seconds in ((access, "access", ACCESS_SECONDS), (refresh, "refresh", REFRESH_SECONDS)):
            state["tokens"][_digest(token)] = {
                "kind": kind,
                "client_id": client.client_id,
                "scopes": scopes,
                "expires_at": now + seconds,
                "grant": grant,
            }
        self._save(state)
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=ACCESS_SECONDS, scope=" ".join(scopes))

    # -- what the SDK's OAuth endpoints call ----------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id in self.new_clients:
            return self.new_clients[client_id]
        stored = self._state()["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(stored) if stored else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        unknown = [str(uri) for uri in client_info.redirect_uris or [] if _app(uri) is None]
        if unknown or not client_info.redirect_uris:
            logger.warning("Refused to register a client with callback %.300r", unknown)
            raise RegistrationError("invalid_redirect_uri", "This server only accepts the callback addresses of Claude and Gemini")
        if len(client_info.model_dump_json()) > MAX_REQUEST_CHARS:
            raise RegistrationError("invalid_client_metadata", "The registration is too large")
        # A client may leave the extra scopes out here and still ask for them when signing in.
        client_info.scope = " ".join([SCOPE, *EXTRA_SCOPES])
        # Registering is open to anyone, so a client reaches the disk only once the owner has signed in with it.
        _remember(self.new_clients, client_info.client_id, client_info)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") not in {self.resource, self.public_url}:
            raise AuthorizeError("invalid_target", "Unknown resource")
        if len(params.model_dump_json()) > MAX_REQUEST_CHARS:
            raise AuthorizeError("invalid_request", "The request is too large")
        key = secrets.token_urlsafe(32)
        sign_in: SignIn = {"client": client, "params": params, "expires_at": time.time() + SIGN_IN_SECONDS}
        _remember(self.sign_ins, key, sign_in)
        return f"{self.public_url}/login?request={key}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        found = self.codes.get(authorization_code)
        return found[0] if found and found[0].client_id == client.client_id else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "The code was already used")
        if self.password_path.stat().st_mtime > authorization_code.expires_at - CODE_SECONDS:
            raise TokenError("invalid_grant", "The password has changed since this sign-in")
        state = self._state()
        state["clients"][client.client_id] = client.model_dump(mode="json", exclude_none=True)
        token = self._issue(state, client, authorization_code.scopes, secrets.token_hex(16))
        self.new_clients.pop(client.client_id, None)
        return token

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        found = self._find(refresh_token, "refresh")
        if not found or found["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=found["scopes"], expires_at=found["expires_at"], resource=self.resource)

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        state = self._state()
        old = state["tokens"].get(_digest(refresh_token.token))
        if old is None:
            raise TokenError("invalid_grant", "The refresh token is no longer valid")
        old["expires_at"] = min(old["expires_at"], int(time.time()) + REFRESH_GRACE_SECONDS)
        return self._issue(state, client, scopes or old["scopes"], old["grant"])

    async def load_access_token(self, token: str) -> AccessToken | None:
        found = self._find(token, "access")
        if not found:
            return None
        return AccessToken(token=token, client_id=found["client_id"], scopes=found["scopes"], expires_at=found["expires_at"], resource=self.resource)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        state = self._state()
        found = state["tokens"].get(_digest(token.token))
        if found:
            state["tokens"] = {key: other for key, other in state["tokens"].items() if other["grant"] != found["grant"]}
            self._save(state)

    # -- the sign-in page -----------------------------------------------------------------------

    async def login(self, request: Request) -> Response:
        key = request.query_params.get("request", "")
        sign_in = self.sign_ins.get(key)
        if not sign_in or sign_in["expires_at"] < time.time():
            return _page("Yêu cầu đăng nhập đã hết hạn. Quay lại ứng dụng và bấm kết nối lần nữa.", status=400)
        app = _app(sign_in["params"].redirect_uri)
        if request.method != "POST":  # HEAD comes here too.
            return _page(app=app)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_FORM_BYTES:
                return _page("Dữ liệu gửi lên quá lớn.", status=413)
        password = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0]
        caller = _caller(request)
        if self._locked(caller):
            return _page("Nhập sai quá nhiều lần. Thử lại sau 15 phút.", status=429)
        # Counted before the slow check, so that parallel guesses cannot slip past the limit.
        self.failures.setdefault(caller, []).append(time.time())
        if not await anyio.to_thread.run_sync(self.check_password, password, limiter=self.password_checks):
            return _page("Sai mật khẩu.", app=app, status=403)
        self.failures.pop(caller, None)
        if self.sign_ins.pop(key, None) is None:
            return _page("Yêu cầu đăng nhập này đã được dùng.", status=400)
        client, params = sign_in["client"], sign_in["params"]
        code = AuthorizationCode(
            code=secrets.token_urlsafe(32),
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + CODE_SECONDS,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.resource,
        )
        _remember(self.codes, code.code, (code, client))
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code.code, state=params.state), status_code=303, headers=_HEADERS)

    def _locked(self, caller: str) -> bool:
        since = time.time() - FAILURE_SECONDS
        self.failures = {who: recent for who, times in self.failures.items() if (recent := [t for t in times if t > since])}
        return len(self.failures.get(caller, [])) >= MAX_FAILURES


def _caller(request: Request) -> str:
    """The visitor's address. Only cloudflared can reach this server, and Cloudflare always sets this header itself."""
    address = request.headers.get("cf-connecting-ip", "")
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return "unknown"
    # One home or server usually owns a whole /64 of IPv6 addresses.
    return str(ipaddress.ip_network(f"{address}/64", strict=False)) if parsed.version == 6 else address


_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
}


def _page(message: str = "", app: str | None = None, status: int = 200) -> HTMLResponse:
    fields = (
        f'<p>{app} muốn dùng kho VOZ trên máy của bạn. Chỉ nhập mật khẩu nếu chính bạn vừa bấm kết nối trong {app}.</p><form method="post">'
        '<label for="password">Mật khẩu</label><input id="password" name="password" type="password" autocomplete="current-password" required autofocus>'
        "<button>Cho phép</button></form>"
    )
    return HTMLResponse(
        '<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>VOZ Knowledge</title>'
        "<style>body{font:16px system-ui;max-width:22rem;margin:15vh auto;padding:0 1rem;color-scheme:light dark}"
        "input,button{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;margin:.4rem 0}.message{font-weight:600}</style>"
        f"<h1>VOZ Knowledge</h1>{f'<p class=message role=alert>{html.escape(message)}</p>' if message else ''}{fields if app else ''}</html>",
        status_code=status,
        headers=_HEADERS,
    )
