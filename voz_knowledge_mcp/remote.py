"""Run the server over HTTP as a connector for claude.ai and Gemini, behind an HTTPS tunnel."""

import argparse
import getpass
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette

from .oauth import EXTRA_SCOPES, SCOPE, OwnerAuth
from .server import build_server

DATA_DIR = Path(os.environ.get("VOZ_DATA_DIR", str(Path.home() / ".voz-mcp")))


def create_app(auth: OwnerAuth) -> Starlette:
    settings = AuthSettings(
        issuer_url=AnyHttpUrl(auth.public_url),
        resource_server_url=AnyHttpUrl(auth.resource),
        required_scopes=[SCOPE],
        validate_token_resource=True,
        client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE, *EXTRA_SCOPES], default_scopes=[SCOPE]),
        revocation_options=RevocationOptions(enabled=True),
    )
    server = build_server(auth=settings, auth_server_provider=auth)
    server.custom_route("/login", methods=["GET", "POST"])(auth.login)
    # Stateless: a restart of this server does not break the conversations that use it.
    return server.streamable_http_app(
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[urlsplit(auth.public_url).netloc], allowed_origins=["https://claude.ai", "https://claude.com"]
        ),
    )


def public_url(value: str) -> str:
    parts = urlsplit(value.rstrip("/"))
    if parts.scheme != "https" or not parts.netloc or parts.path or parts.query or parts.fragment:
        raise argparse.ArgumentTypeError("use an address like https://voz.example.com, without a path")
    return value.rstrip("/")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-url", type=public_url, help="the HTTPS address that the tunnel gives this server")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--set-password", action="store_true", help="choose the sign-in password, sign every client out, and exit")
    args = parser.parse_args()

    if args.set_password:
        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Again: "):
            parser.error("the passwords differ")
        try:
            OwnerAuth("", DATA_DIR).set_password(password)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Saved in {DATA_DIR}")
        return
    if not args.public_url:
        parser.error("--public-url is required")
    auth = OwnerAuth(args.public_url, DATA_DIR)
    if not auth.has_password():
        parser.error("no password yet: run with --set-password first")

    # In the background there is no console. Requests are not logged: their addresses hold sign-in keys.
    handler = RotatingFileHandler(DATA_DIR / "server.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    # force: the MCP library has already sent the log to the console.
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
    # Loopback only: the tunnel is the one way in.
    uvicorn.run(create_app(auth), host="127.0.0.1", port=args.port, access_log=False, log_config=None)


if __name__ == "__main__":
    main()
