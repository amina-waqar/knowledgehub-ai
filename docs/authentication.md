# Authentication, registration and sessions

What the application does today, what was reviewed, and what is deliberately not built yet.

## Registration

`REGISTRATION_MODE` is enforced on the server, in `POST /auth/signup`. The sign-in screen only follows
`GET /auth/config`; hiding a button protects nothing by itself.

| Mode | Who can create an account |
|---|---|
| `closed` (default, also used for any unknown or empty value) | Nobody. `POST /auth/signup` answers 403. Existing users can always sign in. |
| `invite` | Someone holding an unexpired, unused, unrevoked invitation code. |
| `open` | Anyone. Must be set explicitly, including in local development. The tests and the browser tests set it themselves. |

A deployed environment that sets nothing stays closed. Open registration on a public deployment is not
recommended until email verification exists (see below).

### Invitations

- Code: `ll-inv-` plus 32 random bytes, URL-safe (`secrets.token_urlsafe`). Only its SHA-256 is stored.
  The code is returned once, when an administrator creates it, and is never logged or listed again.
- Expiry: 72 hours by default (`INVITATION_DEFAULT_HOURS`), at most 30 days (`INVITATION_MAX_HOURS`).
- Single use: redemption is one conditional `UPDATE ... WHERE redeemed_at IS NULL AND revoked_at IS NULL AND
  expires_at > now`, inside the same transaction as account creation. Two simultaneous sign-ups with one code:
  exactly one wins (tested). If account creation fails after the code was claimed, the transaction rolls back
  and the code is usable again (tested).
- Administration: `POST /admin/invitations`, `GET /admin/invitations`, `DELETE /admin/invitations/{id}`
  (global administrators only). A used invitation cannot be revoked. The workspace page shows a small panel to
  an administrator when the server is in `invite` mode.
- Migration `0005_invitations` is additive (one new table). Tested on SQLite and PostgreSQL, with existing
  accounts and workspaces present.

A new account gets a private personal workspace, in the same transaction.

## Passwords

- New hashes use `bcrypt_sha256` (passlib): the password is first hashed with SHA-256 so bcrypt's 72-byte
  limit cannot silently truncate it. Previously stored plain `bcrypt` hashes still verify and are **not**
  rewritten at login, so existing accounts are untouched. (bcrypt 4.0.1 truncates silently at 72 bytes;
  that matters only for those legacy hashes.)
- Rules: 10 to 128 characters, not the username or the first part of the email, not in a short list of very
  common passwords, not one repeated character. There is no composition rule (upper/lower/digit/symbol);
  length and a common-password check are what the current guidance favours.
  The common-password check is a short built-in list plus common bases followed only by digits or symbols
  (`password1234`, `Welcome!2024`); it is not a breached-password list. A real list is a recommended addition.
- Login checks at most 1,024 characters, so an oversized body cannot be used to burn CPU.
- A wrong username costs about the same work as a wrong password (a dummy hash is verified).

## Throttling

`rate_limit.py`, in memory, sliding window (900 s):

| Counter | Default limit | Key |
|---|---|---|
| Failed sign-ins | 20 | client address |
| Failed sign-ins | 10 | account name (hashed, lower case) |
| Failed sign-ins | 5 | account + address together |
| Sign-up attempts | 10 | client address |

A block lasts until the oldest counted failure leaves the window; nobody is locked out permanently. A
success clears the account and pair counters. The response is 429 with `Retry-After`.

The client address is the socket peer. `X-Forwarded-For` is read only when `TRUSTED_PROXY_COUNT` is greater
than zero, and then the entry that many hops from the right is taken (the part a client cannot forge). Left
at 0 behind a proxy, every user shares the proxy's address; set it to the number of trusted proxies.

**uvicorn's own proxy handling comes first (found in the Milestone 2 acceptance run).** uvicorn runs with `--proxy-headers`
by default and trusts `X-Forwarded-For` from `127.0.0.1` (`--forwarded-allow-ips`). It rewrites the client address
before the application sees it, so when the caller is on the loopback address (a reverse proxy on the same host, or
anyone on the machine) a rotating header evades the address and account-plus-address limits; only the per-account
limit (10) still holds. Measured: with default uvicorn, five wrong passwords then a block, then six spoofed-header
attempts got five more 401s; with `--no-proxy-headers` all six were 429. Callers from other addresses cannot do this.
If the app sits behind a proxy on the same host, start uvicorn with `--no-proxy-headers` and set
`TRUSTED_PROXY_COUNT`, so the one rule in `rate_limit.client_address` decides. The Dockerfile command was not changed
(deployment change); this is an open item before any deployment.

Limits of an in-memory limiter, stated plainly:

- it is lost when the process restarts;
- with several workers or servers each one counts separately, so the real limit is higher by that factor;
- it bounds memory (20,000 keys) and evicts the oldest, so a flood of distinct names can push real entries out;
- per-account limits let an attacker deliberately slow down a victim's sign-in for up to 15 minutes.

A shared store (Redis or a database table) fixes the first two. A table was not added because it would
persist attempted usernames, which is personal data, for a problem that only exists with several workers.

## Enumeration

Sign-up answers 400 with one message for "username taken", "email taken" and a race on either. That removes
the obvious difference in body and status. It does not remove enumeration: the form still tells a person who
types a short password that the password is too short before it checks the name, and timing, retries and the
invitation flow can differ. Only email verification (the response says "check your email" in every case)
closes it. Tests assert that the body and status are identical for the two duplicate cases.
Sign-in gives one message for an unknown user and a wrong password.

## Tokens and sessions

- Access token: a signed JWT, 60 minutes, no renewal, kept in `localStorage`. This is unchanged.
  Any script that runs in the page can read it. The interface renders all log and AI text as text, which is
  the mitigation; an `HttpOnly` cookie with CSRF protection would be the real fix and is a larger change.
- **The session expiry seen in manual testing** was the fixed 60-minute lifetime. Nothing renews the token, and
  the front end only found out when a request returned 401, at which point it cleared everything, including a
  question being written or a long answer in progress.
- What changed: a 401 now opens a "Your session has ended" dialog over the page. The page stays mounted, so
  unsaved text stays. Signing in again (as the same user) swaps the token and carries on. "Leave without
  signing in" goes to the sign-in screen and, after signing in, returns to the same page.
  `sessionStorage` holds only the page name. Passwords, invitation codes, tokens and typed content are never
  written to browser storage (a test checks this). A full page reload while the session is over returns to the
  same page and shows the dialog.
- Not built, with the design: a refresh token (random, hashed at rest, rotating, revocable, 14 days, in an
  `HttpOnly; Secure; SameSite=Strict` cookie) and a short access token (15 minutes); logout and password
  change revoke the refresh token family. This needs a table and a decision on cookies, so it needs approval.

## Bootstrap accounts

The administrator and demo accounts are created at start-up from the environment. If the username or email is
already taken by a different account the application reports which setting conflicts (without any secret),
keeps running, and never overwrites a password or an existing account. The original credentials that were
exposed during development must still be **rotated** before any deployment (below).

## Not built, and what each needs

| Item | Status | What it needs |
|---|---|---|
| Email verification | Not built | An outbound mail provider. A free tier of a transactional provider (a few hundred messages a day) is enough for private beta; or SMTP through an existing mailbox. Needs your approval before any service is chosen or any account is created. Design: random single-use token, hashed at rest, 24 hours; the account cannot sign in or receive an invitation workspace until verified; the response to sign-up is identical whether or not the email exists. |
| Password recovery | Not built | Same mail provider. Design: random token, hashed, 30 minutes, single use, invalidates other reset tokens and (once refresh tokens exist) all sessions; identical response whether or not the account exists; no token is ever logged. Until then, `scripts/set_password.py` run by an operator. |
| Session renewal and revocation | Not built | See "Tokens and sessions". |
| Multi-worker rate limiting | Not built | A shared store. |
| Admin account protections (second factor) | Not built | A decision on a TOTP library. |

## Deployment blockers

1. **Rotate the administrator credentials that were exposed earlier**, and any other secret that appeared in
   logs or shared output. Set a new `SECRET_KEY` (this signs out everyone).
2. Keep `REGISTRATION_MODE=closed` (or `invite`) in any shared environment.
3. Serve only over HTTPS and set `TRUSTED_PROXY_COUNT` correctly.
4. Decide on email verification before opening registration to the public.

## Settings added in this cycle

There is no `.env.example` in the repository, so they are listed here. None is required; the defaults are the
safe ones. Do not edit the existing `.env` to try them: set them in the process environment.

| Setting | Default | Meaning |
|---|---|---|
| `REGISTRATION_MODE` | `closed` | `closed`, `invite` or `open`. |
| `INVITATION_DEFAULT_HOURS` / `INVITATION_MAX_HOURS` | 72 / 720 | Invitation lifetime. |
| `PASSWORD_MIN_LENGTH` / `PASSWORD_MAX_LENGTH` | 10 / 128 | Password length limits. |
| `AUTH_RATE_LIMIT_ENABLED` | `true` | Turn the throttle off (tests only). |
| `LOGIN_FAILURES_PER_IP`, `_PER_ACCOUNT`, `_PER_ACCOUNT_AND_IP`, `SIGNUP_ATTEMPTS_PER_IP`, `AUTH_RATE_WINDOW_SECONDS` | 20, 10, 5, 10, 900 | Throttle limits. |
| `TRUSTED_PROXY_COUNT` | 0 | Reverse proxies whose `X-Forwarded-For` entry is trusted. |
| `SEMANTIC_RETRIEVAL` / `SEMANTIC_MAX_CANDIDATES` | `true` / 400 | Embedding similarity in log matching. |
| `MASK_PERSONAL_DATA` / `PSEUDONYM_KEY` | `true` / derived from `SECRET_KEY` | Pseudonyms for emails, addresses, usernames. |
