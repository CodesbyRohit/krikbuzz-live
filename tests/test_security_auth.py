"""Security, Argon2id auth, scrypt rehash migration, revocation, CORS, WS Origin & headers tests."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from conftest import make_settings
from krikbuzz.app import create_app


@pytest.mark.asyncio
async def test_auth_argon2id_roles_logout_and_revocation():
    app = create_app(make_settings())
    async with TestClient(TestServer(app)) as c:
        # Public signup attempts privilege escalation -> ignored, stays fan
        r = await c.post(
            "/api/auth/signup",
            json={"email": "fan@example.com", "name": "Fan User", "password": "strongpassword", "role": "admin"},
        )
        assert r.status == 200
        data = await r.json()
        assert data["user"]["role"] == "fan"
        token = data["token"]

        # Verify stored password is Argon2id (never plaintext) and token is hashed
        user_row = await app["runtime"].db.get_user_by_email("fan@example.com")
        assert user_row["password_algo"] == "argon2id"
        assert str(user_row["password_hash"]).startswith("$argon2id$")
        assert "strongpassword" not in str(user_row["password_hash"])

        # Me works with Bearer token
        h = {"Authorization": f"Bearer {token}"}
        assert (await c.get("/api/auth/me", headers=h)).status == 200

        # Non-admin denied simulate
        assert (await c.post("/api/matches/demo/simulate", json={}, headers=h)).status == 403

        # Logout revokes session server-side immediately
        assert (await c.post("/api/auth/logout", headers=h)).status == 200
        assert (await c.get("/api/auth/me", headers=h)).status == 401
        assert (await c.post("/api/matches/demo/chat", json={"text": "hello"}, headers=h)).status == 401

        # Security headers enforced
        hr = await c.get("/api/health")
        assert await hr.json() == {"status": "ok"}
        assert hr.headers.get("X-Content-Type-Options") == "nosniff"
        assert hr.headers.get("X-Frame-Options") == "DENY"
        assert "default-src 'self'" in hr.headers.get("Content-Security-Policy", "")
        assert hr.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


@pytest.mark.asyncio
async def test_legacy_scrypt_user_login_auto_rehashes_to_argon2id(tmp_path):
    db_file = tmp_path / "legacy.db"
    salt = secrets.token_bytes(16)
    scrypt_hash = hashlib.scrypt(b"oldpass123", salt=salt, n=16384, r=8, p=1)
    conn = sqlite3.connect(str(db_file))
    conn.executescript("""
        create table users(email text primary key,name,salt,password,role);
        create table sessions(hash primary key,email,expires);
        create table balls(seq integer primary key,innings,ov,data);
        create table picks(email,innings,ov,bucket,points,primary key(email,innings,ov));
        create table chat(id integer primary key,email,name,text,ts);
    """)
    conn.execute("insert into users values(?,?,?,?,?)", ("leg@acy.in", "Legacy", salt, scrypt_hash, "fan"))
    conn.commit()
    conn.close()

    app = create_app(make_settings(db_path=str(db_file)))
    async with TestClient(TestServer(app)) as c:
        r = await c.post("/api/auth/login", json={"email": "leg@acy.in", "password": "oldpass123"})
        assert r.status == 200
        # Verify hash upgraded seamlessly to Argon2id
        u = await app["runtime"].db.get_user_by_email("leg@acy.in")
        assert u["password_algo"] == "argon2id"
        assert str(u["password_hash"]).startswith("$argon2id$")


@pytest.mark.asyncio
async def test_login_throttling_and_cors_ws_origin():
    app = create_app(make_settings(env="production", allowed_origins=("https://krikbuzz.example",), login_max_attempts=3))
    async with TestClient(TestServer(app)) as c:
        await c.post("/api/auth/signup", json={"email": "t@ex.com", "name": "T", "password": "validpassword"})
        # Exhaust failed login attempts
        for _ in range(3):
            r = await c.post("/api/auth/login", json={"email": "t@ex.com", "password": "wrongpassword"})
            assert r.status == 401
        throttled = await c.post("/api/auth/login", json={"email": "t@ex.com", "password": "wrongpassword"})
        assert throttled.status == 429

        # Disallowed CORS preflight rejected
        bad_opt = await c.options("/api/matches", headers={"Origin": "https://evil.attacker"})
        assert bad_opt.status == 403

        # Allowed CORS preflight succeeds
        good_opt = await c.options("/api/matches", headers={"Origin": "https://krikbuzz.example"})
        assert good_opt.status == 204
        assert good_opt.headers.get("Access-Control-Allow-Origin") == "https://krikbuzz.example"

        # Disallowed WebSocket Origin rejected with 403
        ws_bad = await c.get("/ws?matchId=demo&since=0", headers={"Origin": "https://evil.attacker"})
        assert ws_bad.status == 403

        # Malformed JSON and oversized payload return clean JSON errors
        mal = await c.post("/api/auth/login", data="{not-json", headers={"Content-Type": "application/json"})
        assert mal.status == 400
        assert "error" in await mal.json()

        big = await c.post("/api/auth/login", data=b"x" * 20000, headers={"Content-Type": "application/json"})
        assert big.status in (400, 413)
        assert "error" in await big.json()


@pytest.mark.asyncio
async def test_vercel_origin_cors_and_config_js():
    vercel_origin = "https://krikbuzz-live-blond-nine.vercel.app"
    app = create_app(make_settings(env="production", allowed_origins=(vercel_origin,)))
    async with TestClient(TestServer(app)) as c:
        opt = await c.options("/api/matches", headers={"Origin": vercel_origin})
        assert opt.status == 204
        assert opt.headers.get("Access-Control-Allow-Origin") == vercel_origin

        # Real WS upgrade from allowed Vercel Origin succeeds
        ws = await c.ws_connect("/ws?matchId=demo&since=0", headers={"Origin": vercel_origin})
        await ws.close()

        # /config.js loads cleanly without secrets
        cfg_resp = await c.get("/config.js")
        assert cfg_resp.status == 200
        body = await cfg_resp.text()
        assert "KRIKBUZZ_CONFIG" in body
        assert "GEMINI" not in body and "API_KEY" not in body
