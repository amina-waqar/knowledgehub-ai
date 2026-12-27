"""
Registration modes, invitations, signup validation, sign-in throttling, password
hashing and bootstrap accounts. Registration is enforced on the server: nothing
here goes through the frontend.
"""
import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth
import invitations
import main
import models
import passwords
import rate_limit
from config import settings
from conftest import TEST_PASSWORD, login

GOOD = "a-long-enough-passphrase"


@pytest.fixture(autouse=True)
def clean_limits(monkeypatch):
    rate_limit.failures.reset()
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_ENABLED", True)
    yield
    rate_limit.failures.reset()


def signup(client, username="newuser", email=None, password=GOOD, **extra):
    return client.post(
        "/auth/signup",
        json={"username": username, "email": email or f"{username}@example.com", "password": password, **extra},
    )


def mode(monkeypatch, value):
    monkeypatch.setattr(settings, "REGISTRATION_MODE", value)


# --- configuration ---------------------------------------------------------

def test_the_default_is_closed_and_unknown_values_are_closed():
    from config import _registration_mode

    assert _registration_mode(None) == "closed"
    assert _registration_mode("") == "closed"
    assert _registration_mode("OPEN ") == "open"
    assert _registration_mode("public") == "closed"
    assert _registration_mode("true") == "closed"


def test_auth_config_describes_the_mode_without_secrets(client, monkeypatch):
    for value, available, required in (("closed", False, False), ("invite", True, True), ("open", True, False)):
        mode(monkeypatch, value)
        body = client.get("/auth/config").json()
        assert body["registration"] == value
        assert body["signup_available"] is available
        assert body["invite_required"] is required
        assert "SECRET" not in str(body).upper()


# --- closed ----------------------------------------------------------------

def test_closed_refuses_signup_but_existing_users_still_sign_in(client, make_user, monkeypatch):
    make_user("alice")
    mode(monkeypatch, "closed")

    refused = signup(client)
    assert refused.status_code == 403
    assert client.post("/auth/login", json={"username": "alice", "password": TEST_PASSWORD}).status_code == 200
    # Nothing was created.
    assert client.post("/auth/login", json={"username": "newuser", "password": GOOD}).status_code == 401


def test_closed_refuses_even_with_an_invitation_code(client, admin_headers, monkeypatch):
    code = client.post("/admin/invitations", headers=admin_headers, json={}).json()["code"]
    mode(monkeypatch, "closed")

    assert signup(client, invite_code=code).status_code == 403
    mode(monkeypatch, "invite")
    assert signup(client, invite_code=code).status_code == 201  # the refusal did not use it up


# --- invite ----------------------------------------------------------------

def test_invite_mode_needs_a_valid_code(client, admin_headers, monkeypatch):
    mode(monkeypatch, "invite")
    assert signup(client).status_code == 403
    assert signup(client, invite_code="ll-inv-not-a-real-code").status_code == 403

    code = client.post("/admin/invitations", headers=admin_headers, json={"note": "for Sam"}).json()["code"]
    created = signup(client, username="sam", invite_code=code)
    assert created.status_code == 201

    # The new user signs in and has a private workspace of their own.
    headers = login(client, "sam", GOOD)
    workspaces = client.get("/workspaces", headers=headers).json()["workspaces"]
    assert len(workspaces) == 1 and workspaces[0]["role"] == "owner"


def test_an_invitation_works_once(client, admin_headers, monkeypatch):
    mode(monkeypatch, "invite")
    code = client.post("/admin/invitations", headers=admin_headers, json={}).json()["code"]

    assert signup(client, username="first", invite_code=code).status_code == 201
    second = signup(client, username="second", invite_code=code)

    assert second.status_code == 403
    assert client.post("/auth/login", json={"username": "second", "password": GOOD}).status_code == 401


def test_an_expired_invitation_is_refused(client, admin_headers, session_factory, monkeypatch):
    mode(monkeypatch, "invite")
    code = client.post("/admin/invitations", headers=admin_headers, json={}).json()["code"]
    with session_factory() as db:
        row = db.query(models.Invitation).one()
        row.expires_at = invitations.utcnow() - timedelta(minutes=1)
        db.commit()

    assert signup(client, invite_code=code).status_code == 403


def test_a_revoked_invitation_is_refused_and_a_used_one_cannot_be_revoked(client, admin_headers, monkeypatch):
    mode(monkeypatch, "invite")
    made = client.post("/admin/invitations", headers=admin_headers, json={}).json()
    assert client.delete(f"/admin/invitations/{made['id']}", headers=admin_headers).json()["status"] == "revoked"
    assert signup(client, invite_code=made["code"]).status_code == 403

    used = client.post("/admin/invitations", headers=admin_headers, json={}).json()
    assert signup(client, username="joiner", invite_code=used["code"]).status_code == 201
    assert client.delete(f"/admin/invitations/{used['id']}", headers=admin_headers).status_code == 409


def test_a_failed_signup_does_not_use_up_the_invitation(client, admin_headers, make_user, monkeypatch):
    mode(monkeypatch, "invite")
    make_user("taken")
    code = client.post("/admin/invitations", headers=admin_headers, json={}).json()["code"]

    assert signup(client, username="taken", invite_code=code).status_code == 400  # name already used
    assert signup(client, username="fresh", password="short", invite_code=code).status_code == 422
    assert signup(client, username="fresh", invite_code=code).status_code == 201


def test_account_creation_failing_after_redemption_rolls_the_redemption_back(client, admin_headers, session_factory, monkeypatch):
    mode(monkeypatch, "invite")
    code = client.post("/admin/invitations", headers=admin_headers, json={}).json()["code"]

    def explode(db, user):
        raise RuntimeError("workspace creation failed")

    monkeypatch.setattr(main, "create_personal_workspace", explode)
    failed = signup(client, username="unlucky", invite_code=code)
    assert failed.status_code == 500
    assert "workspace creation failed" not in failed.text

    with session_factory() as db:
        assert db.query(models.Invitation).one().redeemed_at is None
        assert db.query(models.User).filter_by(username="unlucky").first() is None

    monkeypatch.undo()
    mode(monkeypatch, "invite")
    assert signup(client, username="unlucky", invite_code=code).status_code == 201


def test_concurrent_redemption_has_exactly_one_winner(tmp_path):
    """Separate connections to one database file race for the same code."""
    engine = create_engine(f"sqlite:///{tmp_path / 'race.db'}", connect_args={"timeout": 30})
    models.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        for name in ("u1", "u2", "u3", "u4", "u5", "u6"):
            db.add(models.User(username=name, email=f"{name}@example.com", hashed_password="x"))
        invitation, code = invitations.create(db, None, 1, None)
        db.commit()
        user_ids = [u.id for u in db.query(models.User).order_by(models.User.id)]

    results, barrier = [], threading.Barrier(len(user_ids))

    def attempt(user_id):
        with factory() as db:
            barrier.wait()
            won = invitations.redeem(db, code, user_id)
            db.commit()
            results.append(won)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in user_ids]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert results.count(True) == 1 and results.count(False) == len(user_ids) - 1


def test_only_global_admins_manage_invitations(client, user_headers, admin_headers):
    assert client.post("/admin/invitations", headers=user_headers, json={}).status_code == 403
    assert client.get("/admin/invitations", headers=user_headers).status_code == 403
    assert client.delete("/admin/invitations/1", headers=user_headers).status_code == 403
    assert client.post("/admin/invitations", json={}).status_code in (401, 403)


def test_the_code_is_shown_once_and_stored_only_as_a_hash(client, admin_headers, session_factory):
    made = client.post("/admin/invitations", headers=admin_headers, json={"note": "n"}).json()
    listed = client.get("/admin/invitations", headers=admin_headers).json()["invitations"]

    assert made["code"].startswith("ll-inv-") and len(made["code"]) > 40
    assert "code" not in listed[0] and made["code"] not in str(listed)
    with session_factory() as db:
        stored = db.query(models.Invitation).one()
        assert made["code"] not in (stored.code_hash, stored.note or "")
        assert stored.code_hash == invitations.hash_code(made["code"]) and len(stored.code_hash) == 64


def test_invitation_length_is_bounded(client, admin_headers):
    made = client.post("/admin/invitations", headers=admin_headers, json={"expires_in_hours": 100000}).json()
    from datetime import datetime
    expires = datetime.fromisoformat(made["expires_at"].replace("Z", "+00:00"))
    created = datetime.fromisoformat(made["created_at"].replace("Z", "+00:00"))
    assert (expires.replace(tzinfo=None) - created.replace(tzinfo=None)).days <= settings.INVITATION_MAX_HOURS // 24 + 1
    assert client.post("/admin/invitations", headers=admin_headers, json={"expires_in_hours": 0}).status_code == 422


def test_codes_are_not_written_to_logs(client, admin_headers, monkeypatch, caplog):
    mode(monkeypatch, "invite")
    with caplog.at_level("DEBUG"):
        code = client.post("/admin/invitations", headers=admin_headers, json={}).json()["code"]
        signup(client, invite_code=code)
        signup(client, username="x2", invite_code=code)
    assert code not in caplog.text


# --- open + validation -----------------------------------------------------

def test_open_mode_creates_an_account_and_a_private_workspace(client, monkeypatch):
    mode(monkeypatch, "open")
    assert signup(client, username="olive").status_code == 201
    assert signup(client, username="pat").status_code == 201
    mine = client.get("/workspaces", headers=login(client, "olive", GOOD)).json()["workspaces"]
    theirs = client.get("/workspaces", headers=login(client, "pat", GOOD)).json()["workspaces"]
    assert {w["id"] for w in mine}.isdisjoint({w["id"] for w in theirs})


@pytest.mark.parametrize("password, fragment", [
    ("short1", "at least"),
    ("x" * 129, "at most"),
    ("aaaaaaaaaaaa", "common"),
    ("password123", "common"),
    ("password1234", "common"),       # found in the Milestone 2 acceptance run: a common base plus digits
    ("Welcome!2024", "common"),
    ("1234567890123", "common"),
    ("newuser", "username"),
])
def test_weak_passwords_are_refused_with_a_reason(client, password, fragment):
    response = signup(client, password=password)
    assert response.status_code == 422
    assert fragment in response.json()["detail"].lower()


@pytest.mark.parametrize("username", ["ab", "has space", "-leading", "semi;colon", "x" * 41, "<script>"])
def test_unusable_usernames_are_refused(client, username):
    assert signup(client, username=username, email="u@example.com").status_code in (422,)


def test_an_invalid_email_is_refused(client):
    assert signup(client, email="not-an-email").status_code == 422


# --- duplicate accounts ----------------------------------------------------

def test_duplicate_username_and_duplicate_email_look_the_same(client, make_user):
    make_user("alice")
    by_name = signup(client, username="alice", email="other@example.com")
    by_name_case = signup(client, username="ALICE", email="other2@example.com")
    by_email = signup(client, username="someone", email="alice@example.com")
    by_email_case = signup(client, username="someone2", email="Alice@Example.com")

    responses = [by_name, by_name_case, by_email, by_email_case]
    assert {r.status_code for r in responses} == {400}
    assert len({r.text for r in responses}) == 1
    assert "alice" not in by_name.text.lower() and "already registered" not in by_name.text


def test_a_duplicate_does_nothing_to_the_existing_account(client, make_user):
    make_user("alice")
    signup(client, username="alice", email="alice@example.com", password="another-long-passphrase")
    assert client.post("/auth/login", json={"username": "alice", "password": TEST_PASSWORD}).status_code == 200
    assert client.post("/auth/login", json={"username": "alice", "password": "another-long-passphrase"}).status_code == 401


def test_the_remaining_enumeration_signals_are_known():
    """
    Documented, not solved: a form error (422) only appears for a well-formed
    request, and a duplicate is a 400, so an attacker can still tell 'taken' from
    'created' by creating an account. Only email verification closes that
    (docs/authentication.md). This test pins what the API says so a change is deliberate.
    """
    assert main.GENERIC_SIGNUP_FAILURE.startswith("We could not create")


# --- sign-in -----------------------------------------------------------------

def test_wrong_username_and_wrong_password_are_indistinguishable(client, make_user):
    make_user("alice")
    wrong_password = client.post("/auth/login", json={"username": "alice", "password": "nope-nope-nope"})
    unknown_user = client.post("/auth/login", json={"username": "nobody", "password": "nope-nope-nope"})

    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()


def test_login_does_the_same_hashing_work_for_a_missing_account(client, monkeypatch):
    calls = []
    real = passwords.verify
    monkeypatch.setattr(passwords, "verify", lambda p, h: calls.append(h) or real(p, h))
    client.post("/auth/login", json={"username": "ghost", "password": "whatever-password"})
    assert len(calls) == 1


def test_repeated_failures_are_throttled_and_then_released(client, make_user, monkeypatch):
    make_user("alice")
    monkeypatch.setattr(settings, "LOGIN_FAILURES_PER_ACCOUNT_AND_IP", 3)
    monkeypatch.setattr(settings, "LOGIN_FAILURES_PER_ACCOUNT", 50)
    for _ in range(3):
        assert client.post("/auth/login", json={"username": "alice", "password": "bad-bad-bad-1"}).status_code == 401

    blocked = client.post("/auth/login", json={"username": "alice", "password": TEST_PASSWORD})
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) > 0
    # Not permanent: once the failures age out the same request works.
    rate_limit.failures.reset()
    assert client.post("/auth/login", json={"username": "alice", "password": TEST_PASSWORD}).status_code == 200


def test_a_correct_sign_in_clears_the_pair_counter(client, make_user, monkeypatch):
    make_user("alice")
    monkeypatch.setattr(settings, "LOGIN_FAILURES_PER_ACCOUNT_AND_IP", 3)
    for _ in range(2):
        client.post("/auth/login", json={"username": "alice", "password": "bad-bad-bad-1"})
    assert client.post("/auth/login", json={"username": "alice", "password": TEST_PASSWORD}).status_code == 200
    for _ in range(2):
        client.post("/auth/login", json={"username": "alice", "password": "bad-bad-bad-1"})
    assert client.post("/auth/login", json={"username": "alice", "password": TEST_PASSWORD}).status_code == 200


def test_guessing_many_accounts_from_one_address_is_throttled(client, monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_FAILURES_PER_IP", 5)
    codes = [client.post("/auth/login", json={"username": f"user{i}", "password": "bad-bad-bad-1"}).status_code for i in range(8)]
    assert codes[:5] == [401] * 5 and set(codes[5:]) == {429}


def test_one_account_attacked_from_many_addresses_is_throttled(monkeypatch):
    monkeypatch.setattr(settings, "LOGIN_FAILURES_PER_ACCOUNT", 4)
    for index in range(4):
        rate_limit.record("login", f"10.0.0.{index}", "alice")
    assert rate_limit.blocked_for("login", "10.9.9.9", "alice") > 0
    assert rate_limit.blocked_for("login", "10.9.9.9", "bob") == 0  # other accounts are unaffected


def test_a_throttled_account_recovers_when_the_window_passes():
    for _ in range(5):
        rate_limit.failures.add("login:user:x", now=1000.0)
    window = settings.AUTH_RATE_WINDOW_SECONDS
    assert rate_limit.failures.retry_after("login:user:x", window, 5, now=1001.0) > 0
    assert rate_limit.failures.retry_after("login:user:x", window, 5, now=1000.0 + window + 1) == 0


def test_signups_are_throttled_per_address(client, monkeypatch):
    mode(monkeypatch, "closed")
    monkeypatch.setattr(settings, "SIGNUP_ATTEMPTS_PER_IP", 3)
    codes = [signup(client, username=f"u{i}").status_code for i in range(5)]
    assert codes == [403, 403, 403, 429, 429]


def test_the_rate_limit_table_is_bounded(monkeypatch):
    monkeypatch.setattr("rate_limit.MAX_KEYS", 50)
    for index in range(500):
        rate_limit.failures.add(f"login:ip:{index}")
    assert len(rate_limit.failures._events) <= 50


# --- addresses behind a proxy ----------------------------------------------

class FakeRequest:
    def __init__(self, peer, forwarded=None):
        self.client = type("C", (), {"host": peer})()
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}


def test_forwarded_headers_are_ignored_unless_proxies_are_trusted(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_COUNT", 0)
    assert rate_limit.client_address(FakeRequest("10.0.0.5", "6.6.6.6")) == "10.0.0.5"


def test_with_one_trusted_proxy_the_address_it_added_is_used(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_COUNT", 1)
    # The client wrote "1.1.1.1"; the proxy appended the real peer.
    assert rate_limit.client_address(FakeRequest("10.0.0.5", "1.1.1.1, 203.0.113.9")) == "203.0.113.9"
    assert rate_limit.client_address(FakeRequest("10.0.0.5", "203.0.113.9")) == "203.0.113.9"


def test_a_header_shorter_than_the_proxy_count_falls_back_to_the_socket(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_COUNT", 2)
    assert rate_limit.client_address(FakeRequest("10.0.0.5", "203.0.113.9")) == "10.0.0.5"
    assert rate_limit.client_address(FakeRequest("10.0.0.5")) == "10.0.0.5"


def test_a_spoofed_header_cannot_dodge_the_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_COUNT", 0)
    monkeypatch.setattr(settings, "LOGIN_FAILURES_PER_IP", 3)
    codes = [
        client.post("/auth/login", json={"username": f"u{i}", "password": "bad-bad-bad-1"},
                    headers={"X-Forwarded-For": f"9.9.9.{i}"}).status_code
        for i in range(5)
    ]
    assert codes[3:] == [429, 429]


# --- passwords ---------------------------------------------------------------

def test_long_passwords_are_fully_significant():
    base = "x" * 80
    stored = passwords.hash_password(base + "A")
    assert passwords.verify(base + "A", stored)
    assert not passwords.verify(base + "B", stored)  # plain bcrypt would call these equal


def test_hashes_already_stored_by_plain_bcrypt_still_verify():
    import bcrypt

    legacy = bcrypt.hashpw(b"old-password-123", bcrypt.gensalt()).decode()
    assert passwords.verify("old-password-123", legacy)
    assert not passwords.verify("old-password-124", legacy)


def test_unicode_and_oversized_passwords_are_handled():
    stored = passwords.hash_password("pässwörd-密码-🔐-long")
    assert passwords.verify("pässwörd-密码-🔐-long", stored)
    assert not passwords.verify("x" * 5000, stored)


def test_new_accounts_use_the_whole_password_hash(client, session_factory, monkeypatch):
    mode(monkeypatch, "open")
    signup(client, username="hashy")
    with session_factory() as db:
        assert db.query(models.User).filter_by(username="hashy").one().hashed_password.startswith("$bcrypt-sha256$")


def test_signing_in_does_not_rewrite_an_existing_hash(client, make_user, session_factory):
    make_user("alice")
    with session_factory() as db:
        before = db.query(models.User).filter_by(username="alice").one().hashed_password
    login(client, "alice")
    with session_factory() as db:
        assert db.query(models.User).filter_by(username="alice").one().hashed_password == before


def test_password_text_never_appears_in_errors(client):
    response = signup(client, password="aaaaaaaaaaaa")
    assert "aaaaaaaaaaaa" not in response.text


# --- sessions ----------------------------------------------------------------

def test_a_token_expires_and_is_refused_afterwards(client, make_user):
    make_user("alice")
    token = auth.create_access_token({"sub": "alice", "user_id": 1, "is_admin": False}, expires_delta=timedelta(seconds=-1))
    assert client.get("/workspaces", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_the_token_lifetime_matches_the_configuration():
    from jose import jwt

    token = auth.create_access_token({"sub": "a", "user_id": 1})
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    lifetime = payload["exp"] - __import__("time").time()
    assert settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60 - 30 < lifetime <= settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60


# --- bootstrap accounts --------------------------------------------------------

@pytest.fixture
def boot_db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    models.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(main, "SessionLocal", factory)
    return factory


def configure(monkeypatch, prefix, username, email, password):
    for key, value in (("USERNAME", username), ("EMAIL", email), ("PASSWORD", password)):
        monkeypatch.setattr(settings, f"{prefix}_{key}", value)


def test_bootstrap_admin_is_created_with_a_workspace(boot_db, monkeypatch, capsys):
    configure(monkeypatch, "BOOTSTRAP_ADMIN", "root", "root@example.com", "bootstrap-secret-123")
    main.bootstrap_admin()
    with boot_db() as db:
        user = db.query(models.User).filter_by(username="root").one()
        assert user.is_admin and db.query(models.WorkspaceMember).filter_by(user_id=user.id).count() == 1
    assert "bootstrap-secret-123" not in capsys.readouterr().out


def test_bootstrap_does_not_overwrite_an_existing_account(boot_db, monkeypatch, capsys):
    with boot_db() as db:
        db.add(models.User(username="root", email="root@example.com", hashed_password="original-hash", is_admin=False))
        db.commit()
    configure(monkeypatch, "BOOTSTRAP_ADMIN", "root", "root@example.com", "bootstrap-secret-123")
    main.bootstrap_admin()
    with boot_db() as db:
        user = db.query(models.User).filter_by(username="root").one()
        assert user.hashed_password == "original-hash" and user.is_admin is False
    assert "not changed" in capsys.readouterr().out


@pytest.mark.parametrize("prefix, runner", [("BOOTSTRAP_ADMIN", "bootstrap_admin"), ("DEMO", "bootstrap_demo_user")])
def test_bootstrap_with_an_email_used_by_another_account_is_reported_not_fatal(boot_db, monkeypatch, capsys, prefix, runner):
    with boot_db() as db:
        db.add(models.User(username="someone", email="shared@example.com", hashed_password="h"))
        db.commit()
    configure(monkeypatch, prefix, "newcomer", "shared@example.com", "bootstrap-secret-123")

    getattr(main, runner)()  # must not raise

    with boot_db() as db:
        assert db.query(models.User).filter_by(username="newcomer").first() is None
        assert db.query(models.User).count() == 1
    out = capsys.readouterr().out
    assert "someone" in out and "bootstrap-secret-123" not in out


def test_a_passphrase_that_merely_contains_a_common_word_is_accepted(client):
    assert signup(client, username="phrase", password="my password is a long sentence").status_code == 201
