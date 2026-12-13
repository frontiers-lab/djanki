# ADR 0064 — TOTP two-factor authentication

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0024](0024-session-and-credential-lifecycle.md)

## Context

Djanki sign-in was password-only. A leaked or reused password gave an attacker a
complete session, including edits, rights changes and credential management.
MediaWiki deployments commonly add the OATHAuth extension, which asks for a
time-based one-time password (TOTP) from an authenticator app after the password.
This change adds an equivalent factor without a new dependency.

The design has to preserve the existing session model: Django's session store
remains authoritative, `apps.user.services.sessions.begin_session` still owns the
device projection and auth-event rows, and a browser must not become authenticated
before every factor passes. Recovery from a lost phone must remain possible, and
current CSRF, throttling, password-change and session-expiry behaviour must not be
weakened.

## Decision

### Model

`user.UserTOTP` is one row per account (`OneToOneField`, CASCADE):

- `secret` — base32 RFC 4226 secret, 20 random bytes from `secrets.token_bytes`;
- `confirmed_at` — null while enrollment is in progress;
- `recovery_code_hashes` — JSON list of keyed HMAC-SHA256 digests;
- `last_used_step` — the last accepted TOTP time step;
- `created_at`, `updated_at`.

Disabling deletes the row. Starting enrollment twice reuses the pending secret, so
refreshing the page does not invalidate an authenticator entry that was already
added. A confirmed enrollment cannot be replaced implicitly.

### Secret at rest

The TOTP secret must stay recoverable: the server has to recompute a code on every
sign-in, so unlike a password it cannot be stored as a one-way hash. This release
stores the base32 secret as plaintext in the database and documents the tradeoff
rather than shipping home-grown cryptography.

- Anyone who can read the database or a backup can mint valid codes and must be
  treated as holding every enrolled account. Protect database files, replicas and
  backups exactly like the password hash column.
- `SECRET_KEY` does **not** protect the TOTP secret. It does protect recovery codes:
  each is stored as `HMAC-SHA256(SECRET_KEY, domain || normalized_code)`, so a
  database leak alone does not yield usable recovery codes.
- Rotating `SECRET_KEY` invalidates every outstanding recovery code but leaves TOTP
  working (the secret is independent). Owners can regenerate codes after signing in.
- A future KMS/Fernet-style encryption layer, key rotation and secret re-wrapping
  remain follow-ups; they are not simulated with an ad-hoc cipher here.

### Algorithm and replay protection

`apps.user.services.totp` uses only the standard library:

- RFC 4231/4226 HMAC-SHA1 HOTP with dynamic truncation;
- RFC 6238 TOTP, 30-second steps, six digits, accepting `current_step - 1`,
  `current_step` and `current_step + 1`;
- `secrets.compare_digest` for every code comparison; non-numeric or wrong-length
  input is rejected before any candidate is computed;
- `verify_code` returns the matched step. `verify_totp_for_user` persists it with a
  conditional update (`last_used_step IS NULL OR last_used_step < step`), so a code
  cannot be reused inside its window. The conditional update works on SQLite, where
  `select_for_update()` is a no-op, and on PostgreSQL.

### Enrollment and recovery codes

`start_enrollment` creates or returns the pending row. The browser shows the base32
secret and an `otpauth://totp/...` provisioning URI labelled with the username and
`SiteConfig.site_name`. `confirm_enrollment` verifies one code, sets `confirmed_at`,
stores ten hash digests and returns the plaintext recovery codes exactly once. The
confirmation step is also stored as `last_used_step`, so the proof code cannot be
replayed at sign-in.

Recovery codes use an unambiguous uppercase alphabet (no `I`, `O`, `0` or `1`) and
display as `XXXXX-XXXXX`. Verification normalizes case, spaces and hyphens, compares
every stored digest in constant time, and removes only the matching digest. A code
is therefore single-use. Ten codes are issued; the preferences page shows how many
remain.

Disabling requires the current password plus a current TOTP code **or** a recovery
code, so a lost authenticator can still remove the factor. Regenerating recovery
codes requires the password plus a current TOTP code; a recovery code is refused
because it is the credential being replaced. Both actions write private
`AuthEvent` rows (`auth.totp_disabled`, `auth.totp_recovery_regenerated`).

### Sign-in flow

`login_view` still authenticates the password first. When `has_confirmed_totp(user)`
is true it stores a short-lived pending record in the session and renders the code
form instead of calling `login()`:

- the pending record holds the user id, chosen `remember` tier, safe `next` target,
  backend name, issue time, attempt count and a keyed fingerprint of the password
  hash — never the password, secret or code;
- it expires after five minutes, is discarded when the account becomes inactive or
  deleted, when the TOTP factor disappears, or when the password hash changes;
- `TOTP_MAX_ATTEMPTS` (5) wrong codes discard the pending step and require a fresh
  password entry; the identifier is also subject to the existing
  `DJANKI_LOGIN_FAILURE_LIMIT` because each wrong code writes `auth.login_failed`
  with `details.stage = "totp"`;
- `login()` and `begin_session()` run only after `verify_second_factor()` accepts a
  TOTP or recovery code, so no `UserSession` row exists before the second factor.

The first form keeps its existing generic "username and password do not match"
message. The code form is only reachable after a correct password, and reports a
generic "code is not correct" retry; it does not expose the account's TOTP secrets
or recovery state. `?restart=1` abandons a pending step so another account can sign
in. An account with only an unconfirmed enrollment signs in exactly as before.

### Browser surfaces

- `/login/` renders the password form or, while a pending step exists, the code
  form. The second form has its own CSRF token and a hidden `step=totp` marker.
- `/preferences/?section=security` shows the current state. "Not enabled" offers
  setup; a pending enrollment shows the secret, provisioning URI and confirm form;
  an enabled factor shows recovery codes remaining, the one-time code list after
  confirmation or regeneration, and CSRF-protected disable/regenerate forms with
  password re-entry.
- Every response that carries the secret or plaintext recovery codes is rendered
  with `Cache-Control: no-store`, matching the API-token and bot-password surfaces.
  Secrets and codes are never redirected through a message, stored in the session or
  written to an `AuthEvent`.

### Compatibility and scope

- No new dependency, no API change and no change to API-token, bot-password or
  OAuth2 authentication. This factor gates interactive password sign-in; services
  that authenticate through tokens keep their existing contracts.
- Existing sessions are not revoked on enrollment. An owner who wants to remove
  sessions created before 2FA should use "sign out all other sessions"; making
  enrollment revoke them is a possible follow-up.
- Password reset still only resets the password. A reset does not remove the
  second factor, so possession of the mailbox alone cannot bypass TOTP. An owner
  who loses both the authenticator and the recovery codes needs an operator to
  clear the `UserTOTP` row; that procedure is documented here and in
  `docs/apps/user/index.md`.

## Consequences

- A stolen password alone no longer yields a session for an enrolled account.
- Operators must protect database backups as credential material because the TOTP
  secret is plaintext at rest.
- `SECRET_KEY` rotation is safe for TOTP but invalidates recovery codes; users can
  regenerate them from preferences.
- Throttling is shared with password failures, so an attacker who knows the password
  cannot brute-force codes without also triggering the existing identifier limit.
- The `UserTOTP` row cascades with the account and is removed by soft-delete flows
  only when the account row itself is deleted; soft-deleted accounts cannot sign in
  because the backend and pending-step checks reject them.
- New template and form strings are plain English (login step, security section)
  because the shared interface-message registry is coordinator-owned. A later
  `extract_interface_messages` pass can register them for translation without a
  behaviour change.

## Rejected alternatives

- **`pyotp` or another TOTP package.** Rejected: the RFC algorithm is small, the
  project avoids new dependencies, and a pure-stdlib implementation can be pinned
  to the exact window and constant-time rules this service needs.
- **Storing a hash of the TOTP secret.** Rejected: the server must recompute codes,
  so a hash cannot work. A reversible secret is unavoidable without hardware tokens
  or a public-key protocol.
- **A self-rolled encryption scheme keyed by `SECRET_KEY`.** Rejected for this
  release: an ad-hoc stream cipher provides a false sense of at-rest protection,
  cannot rotate keys cleanly and is easy to get wrong. Documenting the plaintext
  limitation and recommending database/backup controls is more honest. A real
  KMS/Fernet integration can replace it later.
- **SDK-style 2FA with a per-session "verified" flag.** Rejected: it would create a
  second source of truth beside Django's session and the `UserSession` projection,
  and a bug there could leave a session authenticated without the second factor.
- **Marking the session authenticated and then gating views with middleware.**
  Rejected: any view, API, or future route that forgets the middleware would accept
  a password-only session. The login view must not call `login()` until the code
  passes.
- **Accepting recovery codes for regeneration.** Rejected: the code being replaced
  should not authorize issuing its replacements; requiring a TOTP code ensures the
  authenticator is still present.
- **Replacing the pending step with a second URL/token in the URL.** Rejected: the
  session already carries the unauthenticated browser context, and a URL token would
  add leak surface (referrers, logs) without improving the trust model.
