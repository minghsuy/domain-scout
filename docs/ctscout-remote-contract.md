# CTScout remote `/scan` contract

The keyed remote adapter supports exactly `X-API-Version: 2026-09-11` and
`2026-11-04` (current at review). Missing, older, intermediate unreviewed, and
future versions fail with `CTScoutSchemaError`. Updating a version constant
alone is insufficient: the response body and its semantics must be reviewed.

Reviewed public contract versions: `2026-09-11` and `2026-11-04`.
The synthetic consumer fixtures identify provenance only by these public
contract version identifiers.

Both reviewed versions add `snapshot` relative to the adapter's retired
`2026-07-11` contract. It is a required body field containing a calendar date
(`YYYY-MM-DD`) or explicit `null` when the warehouse sync date is unknown.
The adapter validates it even for empty and semantic responses. It is advisory
metadata, does not affect scoring, and does not prove that all rows came from
one atomic warehouse generation.

Only `domains` on the authoritative `match_type: "exact"` path become CT
records. `org_match_strategy` remains the precision signal: `substring`,
`word`, or `normalized` for organization queries; `not_applicable` for seed
queries. An exact path is not itself a precise organization match. Empty
results return no records; semantic `candidates` raise an explicit unsupported
fallback error and require separate corroboration.

All four attribution annotations remain required booleans on mapped rows:
`is_top_org_for_apex`, `apex_contested`, `apex_bulk_infra`, and `dns_verified`.
Certificate-volume attribution is safe only for a top, uncontested,
non-bulk-infrastructure, DNS-verified row. Counts and these flags are preserved
alongside the actual response version in `EvidenceRecord.ctscout_attribution`.
No count conversion or ownership inference is added:

- In `2026-09-11`, counts are running totals; top/contested flags compare raw
  organization spellings.
- In `2026-11-04`, distinct certificate and SAN hostname counts over collected
  history require a completed full resync. Old running totals remain until
  that resync completes; the API version and `snapshot` date alone do not
  establish its completion. Top/contested flags compare organizations
  by normalized name and subject country, summing spellings for the top pick
  (changed upstream in `2026-11-03`). These changes affect values, not shape;
  a volume winner still needs the same attribution safeguards.

## Before promoting a Worker `/scan` contract change

1. Review the proposed public contract version, response shapes, and field
   semantics, including cached, empty, and semantic paths. Check operational
   prerequisites for meaning changes as well as field additions/removals.
2. Check the version and every successful `POST /scan` shape against this
   adapter's allowlists and consumer fixtures in `domain_scout/tests/fixtures/`.
   Update fixtures with synthetic organizations and reserved example domains;
   never capture credentials, customer queries, or query logs. Record provenance
   only as public contract version identifiers; exclude private repository
   references, revisions, and implementation paths from public artifacts and
   commit messages. The legacy fixture must continue to demonstrate explicit
   old-version refusal.
3. Update the explicit reviewed version set, validators, tests, this document,
   and changelog together. Confirm that unknown versions/decision fields and
   malformed bodies still fail closed, empty results remain empty, and
   semantic candidates never become authoritative evidence. Run
   `uv run --frozen pytest domain_scout/tests/test_ctscout_remote.py --no-cov`
   plus the repository's lint, format, type, and mocked-unit checks.
4. Before closing issue #216, obtain an operator-approved keyed smoke check
   of a successful `/scan` after cross-repo tests pass on default branches.
   Do not record keys or customer data. The source/fixture checks here do not
   establish a confirmed production incident or replace that operational gate.
