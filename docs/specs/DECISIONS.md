# Architecture decisions for the learning loop

[Scope and data flow](REVIEW-INTELLIGENCE.md) · [Delivery](DELIVERY.md) · [Epic #38](https://github.com/ceckert/cuttlecouncil/issues/38)

## Keep the decision advisory

The first release collects outcomes and compares policies. The live scheduler retains deterministic scope and routing, except for reserving mandatory correctness first. Only off and shadow are valid classifier modes. A prediction must never change provider eligibility, release a hold, alter what gets published, enqueue a second review, replace the plan or block its receipt. Shadow work uses spare capacity after production. Its input is bounded, allowlisted metadata. No patch, names, logs or comment text go to this extra call. The existing review process has its own source disclosure rules.

Use a typed classifier as in [Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev). No Jev account or SDK is required. The host chooses the supported [headless CLI](https://antigravity.google/docs/cli/headless/), model, quota limits and timeout. Fail closed on unsafe billing, eligibility or provenance. A forecast can reject optional work earlier than the standing reserve. It can never authorize more.

## Make observations durable and grades reversible

Retain the model that actually ran, its role, context identity, attempt or cache lineage and finding attribution before consolidation. Keep local state private. Never expose raw evidence, patches, identifiers from private installations or provider responses on shared surfaces. Parse old records as missing evidence. Do not reconstruct historical individual performance from merged findings.

A suggestion from a repair agent is weak evidence. A human judgment or independently verified reproduction can establish a label. Correction supersedes earlier evidence without silently rewriting history. A clean control and a known defect need separate outcomes. An unobserved case stays unknown. Compare the same eligible candidates over independent PR families with mature labels. Abstentions, incomplete retrieval and timeouts belong in delivery metrics.

## Ship a reversible experiment

Use local files under the supervisor state directory, atomic replacements and locks for concurrent writers. Keep background work bounded. A rollback changes a **comparison** version only. Owner approval and a future reviewed change are required for any live learned policy. Until then no sample count activates routing. Live promotion, running project tests on the signed-in host, remote telemetry, third-party API calls and automated purchasing are out of scope.

Accept synthetic offline evidence in tests. Before deployment test installation and rollback from the previous runtime, the signed app bundle, the timer and a no-call fallback. After deployment verify idle/active jobs and fresh polling. Avoid interrupting a batch.
