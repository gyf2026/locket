"""Tests for MCP OAuth 2.1 Authorization Server + RFC 9728 Protected Resource Metadata."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from mcp import Client
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken, ProtectedResourceMetadata

from locket_server.admin import AdminService, ConfigOnlyRuntime
from locket_server.admin_api import admin_router
from locket_server.config import SESSION_COOKIE, hash_password, load_config
from locket_server.mcp_server import build_mcp, http_routes
from locket_server.oauth_mcp import oauth_router
from locket_server.service import MemoryService
from locket_server.skill_api import skill_router
import json
from zoneinfo import ZoneInfo
from locket_server.store import SCHEMA_VERSION, Store, to_iso
from locket_server.timeutil import utcnow

SH = ZoneInfo("Asia/Shanghai")


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


@pytest.fixture
def service(store: Store) -> MemoryService:
    src = store.ensure_source("desk", "device")
    now = utcnow()
    store.add_segment(src, None, now - timedelta(minutes=3), now, "zh", "下午三点交原型")
    return MemoryService(store, SH, status_fn=lambda: {"serve": {"running": False}})


def payload(result) -> dict:  # noqa: ANN001
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def error_text(result) -> str:  # noqa: ANN001
    assert result.is_error
    return result.content[0].text


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "csrf_token hidden input missing"
    return m.group(1)


def _make_app(
    store: Store,
    service: MemoryService,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    password: str = "",
    public_url: str = "",
    require_token: bool = False,
) -> tuple[FastAPI, AdminService, str]:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text("", encoding="utf-8")
    pw_hash = hash_password(password) if password else ""
    cfg = load_config()
    rt = ConfigOnlyRuntime(cfg)
    admin = AdminService(store, rt)
    mcp = build_mcp(service, store.verify_mcp_token, default=None, admin=admin)
    mcp_routes, mcp_session = http_routes(
        mcp,
        store.verify_mcp_token,
        host=cfg.server.host,
        fallback_public_url=lambda: public_url,
        verify_with_resource=lambda tok, res: store.verify_mcp_token(tok, resource=res),
    )

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # noqa: ANN202
        async with mcp_session:
            yield

    app = FastAPI(lifespan=lifespan)
    app.state.password_hash = lambda: pw_hash
    app.state.require_access_token = lambda: require_token
    app.include_router(admin_router(admin, store, service))
    app.include_router(skill_router(mcp, service, store.verify_token))
    app.include_router(
        oauth_router(
            store,
            admin,
            public_url_fn=lambda: public_url,
            require_token_fn=lambda: require_token,
            password_hash_fn=lambda: pw_hash,
        )
    )
    app.router.routes.extend(mcp_routes)
    return app, admin, pw_hash


async def test_www_authenticate_and_discovery_metadata(
    service: MemoryService, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _, _ = _make_app(store, service, tmp_path, monkeypatch)
    transport = httpx.ASGITransport(app=app)
    funnel_headers = {
        "Host": "feng-win11.tail8c8a2d.ts.net:10000",
        "X-Forwarded-Proto": "https",
        "Tailscale-Funnel-Request": "?1",
    }
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
        # Localhost challenge
        r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert r.status_code == 401
        assert (
            r.headers["www-authenticate"]
            == 'Bearer resource_metadata="http://127.0.0.1:8765/.well-known/oauth-protected-resource/mcp"'
        )

        # Invalid token challenge
        r_bad = await http.post(
            "/mcp", json={}, headers={"Authorization": "Bearer nope", **funnel_headers},
        )
        assert r_bad.status_code == 401
        assert (
            r_bad.headers["www-authenticate"]
            == 'Bearer error="invalid_token", resource_metadata='
               '"https://feng-win11.tail8c8a2d.ts.net:10000/.well-known/oauth-protected-resource/mcp"'
        )

        # RFC 9728 metadata (both path-specific and root) + CORS
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            opt = await http.options(path, headers=funnel_headers)
            assert opt.status_code == 204
            assert opt.headers["access-control-allow-origin"] == "*"
            meta_r = await http.get(path, headers=funnel_headers)
            assert meta_r.status_code == 200
            assert meta_r.headers["access-control-allow-origin"] == "*"
            prm = ProtectedResourceMetadata.model_validate(meta_r.json())
            assert str(prm.resource) == "https://feng-win11.tail8c8a2d.ts.net:10000/mcp"
            assert [str(u) for u in prm.authorization_servers] == ["https://feng-win11.tail8c8a2d.ts.net:10000"]

        # RFC 8414 metadata + CORS
        as_opt = await http.options("/.well-known/oauth-authorization-server", headers=funnel_headers)
        assert as_opt.status_code == 204
        as_r = await http.get("/.well-known/oauth-authorization-server", headers=funnel_headers)
        assert as_r.status_code == 200
        assert as_r.headers["access-control-allow-origin"] == "*"
        asm = OAuthMetadata.model_validate(as_r.json())
        assert str(asm.issuer) == "https://feng-win11.tail8c8a2d.ts.net:10000"
        assert str(asm.authorization_endpoint) == "https://feng-win11.tail8c8a2d.ts.net:10000/oauth/authorize"
        assert str(asm.token_endpoint) == "https://feng-win11.tail8c8a2d.ts.net:10000/oauth/token"
        assert str(asm.registration_endpoint) == "https://feng-win11.tail8c8a2d.ts.net:10000/oauth/register"
        assert str(asm.revocation_endpoint) == "https://feng-win11.tail8c8a2d.ts.net:10000/oauth/revoke"
        assert asm.code_challenge_methods_supported == ["S256"]
        assert asm.authorization_response_iss_parameter_supported is True


async def test_dcr_validation_and_multi_google_redirects(
    service: MemoryService, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _, _ = _make_app(store, service, tmp_path, monkeypatch)
    transport = httpx.ASGITransport(app=app)
    google_uris = [
        f"https://oauth-redirect{suffix}.googleusercontent.com/{kind}/test-app"
        for suffix in ("", "-sandbox", "-test", "-qa")
        for kind in ("r", "a")
    ]
    assert len(google_uris) == 8
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
        # 8 Google-style redirect URIs with omitted auth method -> defaults to client_secret_basic
        r = await http.post("/oauth/register", json={"client_name": "Gemini", "redirect_uris": google_uris})
        assert r.status_code == 201
        info = OAuthClientInformationFull.model_validate(r.json())
        assert info.client_id.startswith("lkc_")
        assert info.client_secret and info.client_secret.startswith("lks_")
        assert info.token_endpoint_auth_method == "client_secret_basic"
        assert len(info.redirect_uris or []) == 8

        # Public client (auth_method="none")
        r_pub = await http.post(
            "/oauth/register",
            json={
                "client_name": "MCP Inspector",
                "redirect_uris": ["http://localhost:6274/oauth/callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert r_pub.status_code == 201
        pub = OAuthClientInformationFull.model_validate(r_pub.json())
        assert pub.client_secret is None

        # Reject insecure non-loopback http redirect_uri
        r_http = await http.post("/oauth/register", json={"redirect_uris": ["http://evil.example/cb"]})
        assert r_http.status_code == 400 and r_http.json()["error"] == "invalid_redirect_uri"

        # Reject fragment
        r_frag = await http.post("/oauth/register", json={"redirect_uris": ["https://ok.example/cb#frag"]})
        assert r_frag.status_code == 400 and r_frag.json()["error"] == "invalid_redirect_uri"

        # Reject unsupported auth method
        r_meth = await http.post(
            "/oauth/register",
            json={"redirect_uris": ["https://ok.example/cb"], "token_endpoint_auth_method": "private_key_jwt"},
        )
        assert r_meth.status_code == 400 and r_meth.json()["error"] == "invalid_client_metadata"


async def test_authorize_security_and_remote_auth(
    service: MemoryService, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _, _ = _make_app(
        store, service, tmp_path, monkeypatch,
        password="secret-console-password",
        public_url="https://locket.example.ts.net:10000",
        require_token=True,
    )
    owner_tok = store.add_token("owner-key", ["owner"], allow_owner=True)
    existing_tok = store.add_token("existing-agent", ["work:read", "work:write"], client="cursor")
    assert existing_tok

    transport = httpx.ASGITransport(app=app)
    funnel = {"Host": "locket.example.ts.net:10000", "X-Forwarded-Proto": "https", "Tailscale-Funnel-Request": "?1"}
    async with httpx.AsyncClient(transport=transport, base_url="https://locket.example.ts.net:10000") as http:
        reg = (await http.post(
            "/oauth/register",
            json={"client_name": "Gemini", "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/g"]},
            headers=funnel,
        )).json()
        cid, csecret = reg["client_id"], reg["client_secret"]
        redirect_uri = reg["redirect_uris"][0]
        verifier, challenge = _pkce_pair()

        # Unknown client -> 400 HTML directly (no redirect)
        r_bad_client = await http.get("/oauth/authorize", params={"client_id": "nope", "redirect_uri": redirect_uri}, headers=funnel)
        assert r_bad_client.status_code == 400 and r_bad_client.headers["content-type"].startswith("text/html")

        # Unregistered redirect_uri -> 400 HTML directly (no redirect)
        r_bad_uri = await http.get("/oauth/authorize", params={"client_id": cid, "redirect_uri": "https://evil.example/cb"}, headers=funnel)
        assert r_bad_uri.status_code == 400 and "form-action" not in r_bad_uri.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in r_bad_uri.headers["content-security-policy"]

        # Missing PKCE for DCR client -> redirect with error & iss
        r_no_pkce = await http.get(
            "/oauth/authorize",
            params={"client_id": cid, "redirect_uri": redirect_uri, "response_type": "code", "state": "s1"},
            headers=funnel,
            follow_redirects=False,
        )
        assert r_no_pkce.status_code == 303
        q = parse_qs(urlparse(r_no_pkce.headers["location"]).query)
        assert q["error"] == ["invalid_request"] and q["state"] == ["s1"]
        assert q["iss"] == ["https://locket.example.ts.net:10000"]

        # Plain PKCE rejected
        r_plain = await http.get(
            "/oauth/authorize",
            params={
                "client_id": cid, "redirect_uri": redirect_uri, "response_type": "code",
                "code_challenge": challenge, "code_challenge_method": "plain", "state": "s2",
            },
            headers=funnel,
            follow_redirects=False,
        )
        assert r_plain.status_code == 303
        assert parse_qs(urlparse(r_plain.headers["location"]).query)["error"] == ["invalid_request"]

        # GET consent page: unauthenticated visitor does NOT see existing connection names
        g = await http.get(
            "/oauth/authorize",
            params={
                "client_id": cid, "redirect_uri": redirect_uri, "response_type": "code",
                "code_challenge": challenge, "code_challenge_method": "S256", "state": "st1",
                "resource": "https://locket.example.ts.net:10000/mcp",
            },
            headers=funnel,
        )
        assert g.status_code == 200
        assert "form-action" not in g.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in g.headers["content-security-policy"]
        assert "existing-agent" not in g.text
        csrf = _extract_csrf(g.text)

        # CSRF mismatch -> 400
        r_csrf = await http.post(
            "/oauth/authorize",
            data={
                "client_id": cid, "redirect_uri": redirect_uri, "state": "st1",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "csrf_token": "wrong", "action": "approve", "password": "secret-console-password",
            },
            headers=funnel,
        )
        assert r_csrf.status_code == 400

        # Unauthenticated remote POST -> 401
        r_unauth = await http.post(
            "/oauth/authorize",
            data={
                "client_id": cid, "redirect_uri": redirect_uri, "state": "st1",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "csrf_token": csrf, "action": "approve", "password": "wrong",
            },
            headers=funnel,
        )
        assert r_unauth.status_code == 401
        csrf = _extract_csrf(r_unauth.text)

        # Deny -> redirect with access_denied
        r_deny = await http.post(
            "/oauth/authorize",
            data={
                "client_id": cid, "redirect_uri": redirect_uri, "state": "st-deny",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "csrf_token": csrf, "action": "deny",
            },
            headers=funnel,
            follow_redirects=False,
        )
        assert r_deny.status_code == 303
        dq = parse_qs(urlparse(r_deny.headers["location"]).query)
        assert dq["error"] == ["access_denied"] and dq["state"] == ["st-deny"]
        assert dq["iss"] == ["https://locket.example.ts.net:10000"]

        # Valid console password -> sets session cookie & issues code
        g2 = await http.get(
            "/oauth/authorize",
            params={
                "client_id": cid, "redirect_uri": redirect_uri, "response_type": "code",
                "code_challenge": challenge, "code_challenge_method": "S256", "state": "st-pw",
            },
            headers=funnel,
        )
        csrf2 = _extract_csrf(g2.text)
        r_forbid = await http.post(
            "/oauth/authorize",
            data={
                "client_id": cid, "redirect_uri": redirect_uri, "state": "st-pw",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "csrf_token": csrf2, "action": "approve", "password": "secret-console-password",
                "preset": "custom", "scope": "admin",
            },
            headers=funnel,
            follow_redirects=False,
        )
        assert r_forbid.status_code == 400
        csrf3 = _extract_csrf(r_forbid.text)

        # Session cookie was not set on failed scope validation; use owner token to bind existing agent
        r_bind_owner = await http.post(
            "/oauth/authorize",
            data={
                "client_id": cid, "redirect_uri": redirect_uri, "state": "st-own",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "csrf_token": csrf3, "action": "approve", "owner_token": owner_tok,
                "bind_mode": "existing", "existing_name": "owner-key",
            },
            headers=funnel,
            follow_redirects=False,
        )
        assert r_bind_owner.status_code == 400
        csrf4 = _extract_csrf(r_bind_owner.text)

        r_ok = await http.post(
            "/oauth/authorize",
            data={
                "client_id": cid, "redirect_uri": redirect_uri, "state": "st-ok",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "csrf_token": csrf4, "action": "approve", "password": "secret-console-password",
                "bind_mode": "existing", "existing_name": "existing-agent",
            },
            headers=funnel,
            follow_redirects=False,
        )
        assert r_ok.status_code == 303
        assert f"{SESSION_COOKIE}=" in r_ok.headers.get("set-cookie", "")
        ok_q = parse_qs(urlparse(r_ok.headers["location"]).query)
        assert ok_q["code"][0].startswith("lkcode_")
        assert ok_q["state"] == ["st-ok"]
        assert ok_q["iss"] == ["https://locket.example.ts.net:10000"]

        # Token exchange via Basic Auth succeeds
        basic = base64.b64encode(f"{cid}:{csecret}".encode()).decode()
        tok_r = await http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": ok_q["code"][0],
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
            headers={"Authorization": f"Basic {basic}", **funnel},
        )
        assert tok_r.status_code == 200
        oauth_tok = OAuthToken.model_validate(tok_r.json())
        assert oauth_tok.access_token.startswith("lko_")
        assert oauth_tok.refresh_token and oauth_tok.refresh_token.startswith("lkr_")

        # Code replay fails and revokes previously issued tokens
        replay_r = await http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": ok_q["code"][0],
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "client_id": cid,
                "client_secret": csecret,
            },
            headers=funnel,
        )
        assert replay_r.status_code == 400 and replay_r.json()["error"] == "invalid_grant"
        assert store.verify_mcp_token(oauth_tok.access_token) is None


async def test_end_to_end_oauth_mcp_isolation_refresh_and_revoke(
    service: MemoryService, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp.client.streamable_http import streamable_http_client

    app, _, _ = _make_app(store, service, tmp_path, monkeypatch)
    static_token = store.add_token("static-client", ["read"])
    transport = httpx.ASGITransport(app=app)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
            # Register public DCR client (localhost without password -> direct owner approval)
            reg = (await http.post(
                "/oauth/register",
                json={
                    "client_name": "Web MCP",
                    "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/web"],
                    "token_endpoint_auth_method": "none",
                },
            )).json()
            cid = reg["client_id"]
            redirect_uri = reg["redirect_uris"][0]
            verifier, challenge = _pkce_pair()

            g = await http.get("/oauth/authorize", params={
                "client_id": cid, "redirect_uri": redirect_uri, "response_type": "code",
                "code_challenge": challenge, "code_challenge_method": "S256",
                "state": "xyz", "resource": "http://127.0.0.1:8765/mcp",
            })
            assert g.status_code == 200
            csrf = _extract_csrf(g.text)

            r_auth = await http.post(
                "/oauth/authorize",
                data={
                    "client_id": cid, "redirect_uri": redirect_uri, "state": "xyz",
                    "code_challenge": challenge, "code_challenge_method": "S256",
                    "resource": "http://127.0.0.1:8765/mcp",
                    "csrf_token": csrf, "action": "approve",
                    "connection_name": "gemini-web", "preset": "readonly",
                },
                follow_redirects=False,
            )
            assert r_auth.status_code == 303
            code = parse_qs(urlparse(r_auth.headers["location"]).query)["code"][0]

            # Wrong verifier fails
            bad_v = await http.post("/oauth/token", data={
                "grant_type": "authorization_code", "code": code,
                "redirect_uri": redirect_uri, "client_id": cid, "code_verifier": "x" * 64,
            })
            assert bad_v.status_code == 400 and bad_v.json()["error"] == "invalid_grant"

            # Valid exchange
            tok_r = await http.post("/oauth/token", data={
                "grant_type": "authorization_code", "code": code,
                "redirect_uri": redirect_uri, "client_id": cid, "code_verifier": verifier,
                "resource": "http://127.0.0.1:8765/mcp",
            })
            assert tok_r.status_code == 200
            tok = tok_r.json()
            access_token = tok["access_token"]
            refresh_token = tok["refresh_token"]

            # Strictly scoped to /mcp: rejected by /api/admin/* and /api/skill/*
            assert (await http.get("/api/admin/overview", headers={"Authorization": f"Bearer {access_token}"})).status_code == 401
            assert (await http.get("/api/skill/tools", headers={"Authorization": f"Bearer {access_token}"})).status_code == 401

        # End-to-end Streamable HTTP MCP with OAuth access token
        mcp_http = httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8765",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        async with mcp_http, Client(streamable_http_client("http://127.0.0.1:8765/mcp", http_client=mcp_http)) as client:
            perms = payload(await client.call_tool("get_my_permissions", {}))
            assert perms["principal"] == "gemini-web"
            assert perms["categories"]["transcript"]["read"] is True
            assert perms["categories"]["memory"]["write"] is False
            hits = payload(await client.call_tool("search_transcript", {"query": "原型"}))
            assert hits["items"][0]["source"] == "desk"
            assert "write" in error_text(await client.call_tool("report", {"items": [{"type": "note", "statement": "x"}]}))

        # Static Bearer token still works identically on /mcp
        static_http = httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8765",
            headers={"Authorization": f"Bearer {static_token}"},
        )
        async with static_http, Client(streamable_http_client("http://127.0.0.1:8765/mcp", http_client=static_http)) as client:
            hits = payload(await client.call_tool("search_transcript", {"query": "原型"}))
            assert hits["items"][0]["source"] == "desk"

        # Refresh token rotation + revoke
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
            ref_r = await http.post("/oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": cid,
            })
            assert ref_r.status_code == 200
            tok2 = ref_r.json()
            assert tok2["access_token"] != access_token
            assert tok2["refresh_token"] != refresh_token

            # Within 60s grace old refresh still works
            ref_grace = await http.post("/oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": cid,
            })
            assert ref_grace.status_code == 200

            # After grace window old refresh is rejected and revokes chain
            old_ts = to_iso(datetime.now(UTC) - timedelta(seconds=120))
            with store._tx() as c:
                c.execute("UPDATE oauth_tokens SET replaced_at = ? WHERE access_hash = ?", (old_ts, store._query(
                    "SELECT access_hash FROM oauth_tokens WHERE replaced_at IS NOT NULL LIMIT 1")[0]["access_hash"]))
            ref_stale = await http.post("/oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": cid,
            })
            assert ref_stale.status_code == 400 and ref_stale.json()["error"] == "invalid_grant"

            # Revoke/rotate underlying connection invalidates OAuth access & refresh tokens
            store.add_token("temp-check", ["read"])
            r_fresh = store.issue_oauth_tokens(
                int(store._query("SELECT id FROM tokens WHERE name='temp-check'")[0]["id"]),
                cid, scope="mcp", resource="http://127.0.0.1:8765/mcp",
            )
            assert store.verify_mcp_token(r_fresh["access_token"], resource="http://127.0.0.1:8765/mcp") is not None
            store.revoke_token("temp-check")
            assert store.verify_mcp_token(r_fresh["access_token"], resource="http://127.0.0.1:8765/mcp") is None
            r_after_rev = await http.post("/oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": r_fresh["refresh_token"], "client_id": cid,
            })
            assert r_after_rev.status_code == 400

            # /oauth/revoke revokes active token
            r_fresh2 = store.issue_oauth_tokens(
                int(store._query("SELECT id FROM tokens WHERE name='gemini-web'")[0]["id"]),
                cid, scope="mcp", resource="http://127.0.0.1:8765/mcp",
            )
            assert store.verify_mcp_token(r_fresh2["access_token"]) is not None
            rev_r = await http.post("/oauth/revoke", data={"token": r_fresh2["access_token"], "client_id": cid})
            assert rev_r.status_code == 200
            assert store.verify_mcp_token(r_fresh2["access_token"]) is None


async def test_manual_oauth_client_admin_api(
    service: MemoryService, store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, admin, _ = _make_app(store, service, tmp_path, monkeypatch, require_token=True)
    owner_tok = store.add_token("owner-cli", ["owner"], allow_owner=True)
    admin_tok = store.add_token("mgr", ["admin", "read"])
    bounded_tok = store.add_token("proj-reader", ["work:read"], projects={})
    assert bounded_tok
    transport = httpx.ASGITransport(app=app)
    owner_h = {"Authorization": f"Bearer {owner_tok}", "X-Locket-Admin": "1"}
    admin_h = {"Authorization": f"Bearer {admin_tok}", "X-Locket-Admin": "1"}
    bounded_h = {"Authorization": f"Bearer {bounded_tok}", "X-Locket-Admin": "1"}

    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
        # Project-bounded / non-admin token is forbidden
        assert (await http.get("/api/admin/oauth/clients", headers=bounded_h)).status_code == 403
        assert (await http.post(
            "/api/admin/oauth/clients",
            json={"name": "Blocked", "redirect_uris": ["https://vertexaisearch.cloud.google.com/oauth-redirect"]},
            headers=bounded_h,
        )).status_code == 403

        # Owner creates manual client
        c_r = await http.post(
            "/api/admin/oauth/clients",
            json={"name": "Gemini", "redirect_uris": ["https://vertexaisearch.cloud.google.com/oauth-redirect"]},
            headers=owner_h,
        )
        assert c_r.status_code == 200
        created = c_r.json()
        cid, csecret = created["client_id"], created["client_secret"]
        assert cid.startswith("lkc_") and csecret.startswith("lks_")
        assert created["created_by"] == "owner-cli"

        # Non-owner manager cannot see or delete owner's OAuth client
        assert (await http.get("/api/admin/oauth/clients", headers=admin_h)).json()["items"] == []
        assert (await http.post(
            "/api/admin/oauth/clients/delete", json={"client_id": cid}, headers=admin_h,
        )).status_code == 403

        # Non-owner manager CAN create, list, and delete its own OAuth client
        m_r = await http.post(
            "/api/admin/oauth/clients",
            json={"name": "MgrGemini", "redirect_uris": ["https://vertexaisearch.cloud.google.com/oauth-redirect"]},
            headers=admin_h,
        )
        assert m_r.status_code == 200
        mcid = m_r.json()["client_id"]
        assert m_r.json()["created_by"] == "mgr"
        m_items = (await http.get("/api/admin/oauth/clients", headers=admin_h)).json()["items"]
        assert [i["client_id"] for i in m_items] == [mcid]
        # Owner sees both clients
        owner_ids = {i["client_id"] for i in (await http.get("/api/admin/oauth/clients", headers=owner_h)).json()["items"]}
        assert {cid, mcid} <= owner_ids
        assert (await http.post(
            "/api/admin/oauth/clients/delete", json={"client_id": mcid}, headers=admin_h,
        )).status_code == 200
        assert (await http.get("/api/admin/oauth/clients", headers=admin_h)).json()["items"] == []

        # List includes manual client without secret hash
        lst = (await http.get("/api/admin/oauth/clients", headers=owner_h)).json()["items"]
        assert len(lst) == 1 and lst[0]["client_id"] == cid and lst[0]["source"] == "manual"
        assert "client_secret_hash" not in lst[0] and "client_secret" not in lst[0]

        # Token exchange via client_secret_post works for manual client without PKCE
        store.add_token("manual-bind", ["read"])
        tid = int(store._query("SELECT id FROM tokens WHERE name='manual-bind'")[0]["id"])
        code = store.create_oauth_code(cid, tid, "https://vertexaisearch.cloud.google.com/oauth-redirect")
        tok_post = await http.post("/oauth/token", data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "https://vertexaisearch.cloud.google.com/oauth-redirect",
            "client_id": cid,
            "client_secret": csecret,
        })
        assert tok_post.status_code == 200 and tok_post.json()["access_token"].startswith("lko_")

        # Also works via Basic Auth
        code2 = store.create_oauth_code(cid, tid, "https://vertexaisearch.cloud.google.com/oauth-redirect")
        basic = base64.b64encode(f"{cid}:{csecret}".encode()).decode()
        tok_basic = await http.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code2,
                "redirect_uri": "https://vertexaisearch.cloud.google.com/oauth-redirect",
            },
            headers={"Authorization": f"Basic {basic}"},
        )
        assert tok_basic.status_code == 200

        # Reject mixed Basic + form client_secret
        r_mix = await http.post(
            "/oauth/token",
            data={"grant_type": "authorization_code", "code": code2, "client_secret": csecret},
            headers={"Authorization": f"Basic {basic}"},
        )
        assert r_mix.status_code == 400 and r_mix.json()["error"] == "invalid_request"

        # Delete client invalidates issued OAuth tokens
        assert (await http.post("/api/admin/oauth/clients/delete", json={"client_id": cid}, headers=owner_h)).status_code == 200
        assert store.verify_mcp_token(tok_post.json()["access_token"]) is None
        assert store.verify_mcp_token(tok_basic.json()["access_token"]) is None
        assert (await http.get("/api/admin/oauth/clients", headers=owner_h)).json()["items"] == []

    # Manager Agent MCP tools: exposed to admin, hidden from non-admin/bounded
    from locket_server.store import Principal

    mgr_mcp = build_mcp(service, store.verify_mcp_token, Principal("mgr", frozenset({"admin", "read"})), admin=admin)
    async with Client(mgr_mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"list_oauth_clients", "create_oauth_client", "delete_oauth_client"} <= names
        created_mcp = payload(await client.call_tool(
            "create_oauth_client",
            {"name": "ClaudeWeb", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"]},
        ))
        assert created_mcp["client_id"].startswith("lkc_")
        assert created_mcp["client_secret"].startswith("lks_")
        listed_mcp = payload(await client.call_tool("list_oauth_clients", {}))["items"]
        assert [i["client_id"] for i in listed_mcp] == [created_mcp["client_id"]]
        deleted_mcp = payload(await client.call_tool("delete_oauth_client", {"client_id": created_mcp["client_id"]}))
        assert deleted_mcp["ok"] is True

    plain_mcp = build_mcp(service, store.verify_mcp_token, Principal("reader", frozenset({"read"})), admin=admin)
    async with Client(plain_mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert not ({"list_oauth_clients", "create_oauth_client", "delete_oauth_client"} & names)

    bounded_mcp = build_mcp(
        service, store.verify_mcp_token,
        Principal("bnd", frozenset({"work:read"}), projects={}),
        admin=admin,
    )
    async with Client(bounded_mcp) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert not ({"list_oauth_clients", "create_oauth_client", "delete_oauth_client"} & names)


def test_oauth_cli_and_resource_normalization_and_consent_button_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    import argparse
    from locket_server.cli import cmd_oauth
    from locket_server.oauth_mcp import _render_consent_page
    from locket_server.store import normalize_oauth_resource, oauth_resource_matches

    # RFC 3986 resource normalization (case-insensitive scheme & host, default ports stripped)
    assert normalize_oauth_resource("HTTPS://FENG-WIN11.TAIL8C8A2D.TS.NET:443/mcp/") == "https://feng-win11.tail8c8a2d.ts.net/mcp"
    assert oauth_resource_matches(
        "https://feng-win11.tail8c8a2d.ts.net:10000/mcp",
        "HTTPS://FENG-WIN11.TAIL8C8A2D.TS.NET:10000/mcp/",
    )

    # Consent page DOM puts Approve BEFORE Deny so pressing Enter submits Approve
    page = _render_consent_page(
        en=False,
        origin="https://example.ts.net:10000",
        client={"client_id": "lkc_test", "client_name": "Gemini"},
        redirect_uri="https://oauth-redirect.googleusercontent.com/r/g",
        state="s",
        code_challenge="c" * 43,
        code_challenge_method="S256",
        scope="mcp",
        resource="https://example.ts.net:10000/mcp",
        csrf_token="tok",
        is_owner_authed=True,
        has_password=False,
        existing_tokens=[],
        default_conn_name="gemini",
    )
    html_text = page.body.decode("utf-8")
    assert html_text.index('value="approve"') < html_text.index('value="deny"')

    # CLI: locket oauth add / list / delete --json
    monkeypatch.chdir(tmp_path)
    (tmp_path / "locket.toml").write_text("", encoding="utf-8")
    cfg = load_config()
    assert cmd_oauth(argparse.Namespace(
        oauth_command="add", name="Gemini",
        redirect_uri=["https://vertexaisearch.cloud.google.com/oauth-redirect"], json=True,
    ), cfg) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["client_id"].startswith("lkc_") and created["client_secret"].startswith("lks_")

    assert cmd_oauth(argparse.Namespace(oauth_command="list", json=True), cfg) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert [i["client_id"] for i in items] == [created["client_id"]]

    assert cmd_oauth(argparse.Namespace(oauth_command="delete", client_id=created["client_id"], json=True), cfg) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert cmd_oauth(argparse.Namespace(oauth_command="list", json=True), cfg) == 0
    assert json.loads(capsys.readouterr().out)["items"] == []


def test_schema_v37_to_v38_migration(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    db = tmp_path / "v37.sqlite3"
    with closing(Store(db, tmp_path / "audio")) as store:
        store._conn.executescript("""
            DROP TABLE IF EXISTS oauth_tokens;
            DROP TABLE IF EXISTS oauth_auth_codes;
            DROP TABLE IF EXISTS oauth_clients;
            PRAGMA user_version=37;
        """)
    with closing(Store(db, tmp_path / "audio")) as migrated:
        assert migrated._query("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 38
        tables = {r[0] for r in migrated._query("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"oauth_clients", "oauth_auth_codes", "oauth_tokens"} <= tables
    with closing(sqlite3.connect(db)) as raw:
        assert raw.execute("PRAGMA user_version").fetchone()[0] == 38
