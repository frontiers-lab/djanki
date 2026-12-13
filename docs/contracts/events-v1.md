# Outbox Event Contract v1

Status: current. Envelope version `1`.

The core write path appends `core.OutboxEvent` rows in the same transaction as the
domain change. A relay delivers them to a component-specific sink. The envelope
below is transport-neutral: Redis Streams, NATS, Kafka or a test list all carry the
same JSON (ADR 0014, phase 2). The transport is an operational choice; the envelope
is the contract.

## Envelope

```json
{
  "id": "3f6c1a52-2f43-4d0a-9a3e-2b8f1c7d0e11",
  "type": "revision.created",
  "version": 1,
  "occurred_at": "2026-12-05T09:33:00+08:00",
  "aggregate": {"type": "revision", "id": "123"},
  "data": {"page_id": 7, "revision_id": 123, "...": "..."}
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | `string` (UUID) | Event id and the consumer's idempotency key. |
| `type` | `string` | Event type, for example `revision.created`. |
| `version` | `integer` | Payload version for that type. Additive fields keep the version. |
| `occurred_at` | ISO 8601 string | Time the event row was created. |
| `aggregate.type` | `string` | Owning aggregate, currently `revision`. |
| `aggregate.id` | `string` | Aggregate id as text (revision ids are integers). |
| `data` | `object` | Type-specific payload, stored as canonical JSON with sorted keys. |

## Event types

### `revision.created` (version 1)

Emitted by `create_revision`, which every page create, edit, paragraph merge, move,
restore and paragraph-proposal application goes through. Change tags applied by
`create_revision` are written in the same transaction and appear in `tags`.

| Field | Type | Meaning |
| --- | --- | --- |
| `page_id` | `integer` | Page id. |
| `revision_id` | `integer` | Global revid. |
| `page_rev_number` | `integer` | Per-page sequence number. |
| `parent_revision_id` | `integer \| null` | Previous revision, or `null` for the first. |
| `namespace` | `integer` | Page namespace. |
| `title` | `string` | Primary title at this revision. |
| `main_sha1` | `string` | Main-slot canonical text SHA-1. |
| `properties_sha1` | `string` | Properties-slot canonical JSON SHA-1. |
| `actor` | `string` | Author display name or IP. |
| `comment` | `string` | Edit summary. |
| `minor` | `boolean` | Minor edit flag. |
| `bot` | `boolean` | Bot edit flag. |
| `tags` | `array<string>` | Applied change tag names, in application order. Additive within version 1; always present and empty when no tags were applied. |

### `page.deleted` / `page.restored` (version 1)

Emitted by `delete_page` and `restore_page`.

| Field | Type | Meaning |
| --- | --- | --- |
| `page_id` | `integer` | Page id. |

### `revision.deleted` / `revision.restored` (version 1)

Emitted by `suppress_revision` when a revision's visibility changes.

| Field | Type | Meaning |
| --- | --- | --- |
| `page_id` | `integer` | Page id. |
| `revision_id` | `integer` | Global revid. |
| `suppressed` | `boolean` | `true` for `revision.deleted`, `false` for `revision.restored`. |

## Delivery semantics

- **At least once.** The relay calls the sink, then marks `delivered_at`. A crash
  between the two re-delivers the same `id`; consumers must deduplicate by `id`.
- **Ordered by insertion.** Pending events are delivered in ascending row id;
  consumers that need per-page order key on `aggregate.id`.
- **Retries.** A failing sink records `attempts` and `last_error` and leaves the
  event pending; the next relay pass retries it. One failure does not stop the pass.
- **Atomicity.** The event and the domain change commit or roll back together; a
  rejected edit leaves no event.

## Consumers that do not mark delivery

The watchlist email sweep (`manage.py notify_watchlist`) reads `revision.created`
events directly and deliberately leaves `delivered_at` untouched so the relay and
every other consumer still receive them. It deduplicates at the `(user, revision)`
grain with `user.WatchlistNotice`; a repeated pass, a relay retry or a second cron
invocation therefore does not send twice. The event payload's `title`, `actor`,
`comment`, `minor` and `bot` fields are the message source; deleted/suppressed
pages and suppressed revisions are dropped before any message is composed. The
message still passes the `email.send` filter with `kind="watchlist_change"`. See
ADR 0036.

## Relay

```bash
uv run python manage.py relay_outbox --limit 100
```

The sink defaults to `DJANKI_OUTBOX_SINK`, a dotted path to a callable that accepts
one envelope. The built-in default logs routing metadata only (`id`, `type`,
`version`, `occurred_at`, `aggregate`) at info level and the full envelope at debug
level, so user titles, comments and actor names do not land in normal logs. Point the
setting at a real sink to consume payloads; override per run with
`--sink dotted.path.callable`.

## Versioning rules

The rules in [parse-v1](parse-v1.md#versioning-rules) apply unchanged: additive
`data` fields are backward compatible within a type version; removing or changing
the meaning of a field requires a new `version` and a migration window.
