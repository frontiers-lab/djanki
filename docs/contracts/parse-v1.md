# Parser Contract v1

Status: current. Contract name `wikitext-parser`, version `1`.

[ADR 0014](../arch/decisions/0014-replaceable-components-and-language-neutrality.md)
makes the parser a replaceable component: every implementation must expose the same
versioned contract and pass the same conformance suite. This document is the
implementation-neutral contract. The in-process Python protocol
`apps.core.services.parser.WikitextParser` is one adapter; the production Rust
service behind `POST /internal/v1/parse` is another.

## Service endpoint

The first production-facing adapter is `POST /internal/v1/parse`:

```bash
curl -X POST http://127.0.0.1:8000/internal/v1/parse \
  -H 'Content-Type: application/json' \
  -H "X-Djanki-Internal-Token: $DJANKI_INTERNAL_TOKEN" \
  -d '{"wikitext": "#REDIRECT [[Foo]]"}'
```

- The shared token comes from the `DJANKI_INTERNAL_TOKEN` environment setting. When
  it is empty the route returns `404` as if it did not exist; a missing or wrong
  token returns `403` in the standard error envelope.
- Requests must be JSON with a `wikitext` string of at most 1,000,000 characters;
  extra fields are ignored.
- Successful responses carry `X-Djanki-Contract: wikitext-parser/1`.
- The route is excluded from the public OpenAPI document; deployments must also keep
  `/internal/` out of the public ingress.

There are two implementations of this contract:

- the Django route above (`apps/api/views/internal.py`), backed by the registered
  in-process engine;
- the Rust service in `services/parser`, which passes the same
  `parse-v1.json` fixture under `cargo test` and serves the same route on
  `DJANKI_PARSER_BIND` (default `127.0.0.1:8787`).

Set `DJANKI_PARSER_SERVICE_URL` to make Django's parser boundary call the Rust
service (`apps/parser/remote.py`). The client verifies `X-Djanki-Contract` and raises
`parser_service_error` (HTTP 502) on failure or drift.

## Request

The semantic input is one wikitext document:

```json
{"wikitext": "string"}
```

Parse options are reserved for a later, additive version; v1 implementations must
accept their absence. No implementation may depend on Python, Django or a specific
regex engine.

## Response

```json
{
  "redirect_target": "Foo",
  "link_targets": ["Foo", "Bar"],
  "template_targets": ["Greeting"],
  "sections": ["History"],
  "categories": ["Science"],
  "images": ["Photo.jpg"],
  "external_links": ["https://example.com"]
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `redirect_target` | `string \| null` | Title from a first-line `#REDIRECT` / `#重定向` directive, or `null`. |
| `link_targets` | `string[]` | Raw `[[...]]` targets in document order, captions and surrounding whitespace removed. The redirect target's own link is included. |
| `template_targets` | `string[]` | Raw `{{...}}` transclusion names in document order, without parameters. Template parameters (`{{{...}}}`) and incomplete invocations are not reported. |
| `sections` | `string[]` | Heading texts in document order, without the surrounding `=` marks. |
| `categories` | `string[]` | Category-link targets in document order, without the registered namespace prefix or caption. |
| `images` | `string[]` | File/Image link targets in document order, without the registered namespace prefix or caption. |
| `external_links` | `string[]` | Absolute http(s) URLs from `[https://… label]` syntax, in document order, deduplicated. Other schemes are ignored. |

The current version returns structured facts only. Rendered HTML and section
structure are additive fields for a later contract version; adding fields is
backward compatible, removing or re-typing a field requires a new version.

Interwiki prefixes are a rendering concern (ADR 0048): parse-v1 does not consult
the interwiki registry and reports the raw `[[w:Foo]]` target in `link_targets`,
exactly as written. Consumers that render must resolve registered prefixes; the
persisted fact remains the literal wikitext target.

## Conformance suite

The canonical cases are checked in at
[`apps/parser/contracts/parse-v1.json`](../../apps/parser/contracts/parse-v1.json).
The JSON is the source of truth so that Python, Rust and any future Go
implementation run exactly the same cases. Each case is
`{"name", "wikitext", "expected": {"redirect_target", "link_targets",
"template_targets", "sections", "categories", "images", "external_links"}}`.
Case names are unique; the file declares `"contract": "wikitext-parser"` and
`"version": 1`.

Python adapters use `apps.parser.conformance`:

```bash
uv run pytest apps/parser/tests.py -q
```

`check_parser_conformance(parser)` returns a list of failure lines (empty means
pass), and `assert_parser_conformance(parser)` raises `AssertionError`. The test
suite runs the cases against:

- `RegexWikitextParser`, the reference in-process engine;
- `ContractFixtureParser`, a stub replacement that replays the fixture and proves
  the contract does not depend on the reference engine's internals;
- `BrokenParser` and `ExplodingParser`, which must fail, proving the suite is not
  vacuous.

## Versioning rules

1. The contract name and version are declared in the fixture and in this page.
2. Additive response fields are backward compatible within a major version;
   consumers must ignore unknown fields.
3. Removing a field, changing its type or its meaning requires a new
   `parse-v[N].json` fixture and a new page here.
4. A stale implementation fails the suite in CI; the conformance tests are the
   gate, not a checklist that is filled in by hand.
