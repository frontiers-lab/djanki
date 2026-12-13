# ADR 0040: CAPTCHA (ConfirmEdit equivalent)

- **Status:** Accepted
- **Date:** 2026-12-13

## Context

MediaWiki's ConfirmEdit extension puts a CAPTCHA in front of account creation,
anonymous edits and similar write paths. Djanki had no equivalent: a bot could
create accounts and drive the password-reset form without any challenge. A full
CAPTCHA provider (reCAPTCHA, hCaptcha) needs external credentials, network calls
and a service dependency, which is too much for a self-hosted wiki that must run
disconnected.

The gate also has to be optional. Existing deployments, tests and editors should
not see a new field unless an administrator explicitly turns it on.

## Decision

### Setting

`config/settings/base.py` reads `DJANKI_CAPTCHA` from the environment:

- `off` (default) — no challenge and no change to any form or session;
- `simple` — the built-in arithmetic challenge.

Any other value normalizes to `off` rather than failing startup, so a typo
degrades to the previous behaviour.

### Challenge lifecycle

`apps/webui/captcha.py` owns the whole mechanism and adds no model or migration.
A challenge is a session entry (`djanki_captcha`) containing:

- `question` — the visible text, for example `What is 3 + 4?`;
- `answer` — the expected text;
- `issued_at` — a Unix timestamp.

`issue_captcha()` overwrites any pending challenge and returns the question.
`verify_captcha()` removes the entry before comparing, so a submission can never
be replayed. It rejects missing, malformed and expired entries, and compares the
submitted answer with `secrets.compare_digest` to avoid a timing signal. A
challenge is valid for `CAPTCHA_EXPIRY_SECONDS` (ten minutes). When verification
fails the view calls `issue_captcha()` again before re-rendering, so the reader
always sees a usable question.

The answer is stored only in the session and is never rendered. `captcha_enabled()`
is the single runtime check; everything is a no-op when the mode is `off`.

### Scope

The gate applies where ConfirmEdit normally does:

- account registration (`/register/`);
- the password-reset request (`/password-reset/`) as a light anti-abuse measure;
- anonymous page creation (`/new/`) and anonymous edits (`/edit/{title}`).

Signed-in edits are exempt. Views compute
`captcha_enabled() and request.user.is_anonymous`; passing `False` means the form
keeps its original fields and posted data. Registration and password reset are
always anonymous, so they are gated whenever the mode is `simple`.

### Forms and UI

`CaptchaFormMixin` adds a `captcha` field only when the view passes
`captcha_required=True`. `RegisterForm`, `CreatePageForm`, `EditPageForm` and
`PasswordResetRequestForm` use it. The input is numeric, `autocomplete="off"`
and points `aria-describedby` at the visible question and the usage hint.
`webui/_captcha.html` renders the `{% ui %}` label, the question and the errors;
forms are re-rendered with their bound data, so a failed challenge never discards
a draft. The question and hint are `{% ui %}` keys like every other interface
string.

## Consequences

- A deployment can enable a challenge with one environment variable and no
  `migrate` step.
- A failed answer costs one request and produces a new question; a correct one
  still requires normal service-level authorization. The CAPTCHA supplements,
  never replaces, `require()` checks.
- The arithmetic question is a speed bump against scripted form filling, not a
  strong proof of work. It is text-only; there is no audio fallback or image
  distortion. That is an accepted trade-off for the `simple` mode.
- The challenge lives in the session. Registration verifies before `login()`
  rotates the session key, so the flow is unaffected.
- New `{% ui %}` keys make the generated interface registry stale until
  `manage.py extract_interface_messages` runs; translation extraction remains a
  release step.
- Anonymous editing is currently denied by `apps.core.permissions.can()`, so on
  a stock wiki the `/new/` and `/edit/` branches are dormant. The views are wired
  anyway so a deployment that enables anonymous writes gets the gate without
  further code.

## Alternatives considered

- **Third-party CAPTCHA (reCAPTCHA/hCaptcha).** Rejected: network dependency,
  API keys, privacy implications and a hard failure mode when the provider is
  unreachable.
- **Persisted challenge rows.** Rejected: a session entry is sufficient, expires
  with the session, and needs no migration or cleanup job.
- **A package such as `django-simple-captcha`.** Rejected: the task allows no
  new dependency, and its image renderer needs Pillow.
