# Local development on macOS with Arsene backends

Application Python, receipt workers and local HTTPS/Entra run on the Mac.
Development PostgreSQL, RabbitMQ and Neo4j belong on isolated Arsene Podman
services (KAN-137). Production stays separate in Kubernetes. The Mac's native
PostgreSQL/RabbitMQ configuration is a legacy setup, not an additional supported
development backend. On October 27 the services were provisioned, both databases initialized,
and this Mac's `.env.dev` switched to Arsene. PostgreSQL role/database and broker
vhost isolation checks pass. The old Mac configuration and data remain retained.
The m4pro Mac mini workflow has been validated; work MacBook validation was
waived. November 1 checks verified both receipt worker LaunchAgents and the
collector running with established connections to Arsene's development broker.
The web LaunchAgent listens on localhost:8080: `/ledger/health` returns 200,
untrusted receipt requests return 401, and a request using the configured trusted
proxy identity returns 200 against development data. The HTTPS entry point
reaches Microsoft Entra sign-in; prior retained evidence covers callback/logout
and native reload. These checks do not constitute a new interactive login test.

Physical RabbitMQ/Neo4j recovery qualification and independent evidence backup
are tracked in KAN-159; existing logical restore and reboot checks do not prove
physical recovery. Full historical graph scalability and live accepted-data
validation remain under KAN-98. Receipt vision extraction continues in KAN-158.

## Current database topology — October 31, 2026

Paul directed deletion without backups of the native Mac `home_budget` and
`home_budget_test` databases and Arsene `home_budget_test`. Native Homebrew
PostgreSQL is stopped and disabled at login. The remaining application databases
are Arsene `home_budget_dev` and Kubernetes production `home_budget`.
`TEST_DATABASE_URL` is empty; local integration commands refuse to run rather
than using development or production data. Unit tests remain available through
`make test`. Earlier test-database provisioning and validation notes below describe
the retired setup. RabbitMQ test vhost configuration is unchanged.

### Cache-only OCR results before receipt import

Cache rebuilds persist independent OCR runs and passes, even when no receipt
evidence exists. They do not create receipt evidence, expenses, or completed
financial-import statuses. A later `receipts process` import links the existing
OCR run to receipt evidence. Cache-ready and database receipt counts therefore
remain separate. Existing extraction and reviewed financial data are preserved.

For the known historical missing-evidence collector failures, retain original
messages and recover only matching cache-only runs and their passes:

```sh
ledger --env-file .env.dev receipts services restart --only collector
ledger --env-file .env.dev receipts recover-results \
  --evidence-dir .validation/ocr-recovery-preview
ledger --env-file .env.dev receipts recover-results --apply \
  --evidence-dir .validation/ocr-recovery-applied
```

Each evidence directory must be new and remains private. Preview requeues every
message. Recovery saves original bodies/headers, commits each result before ACK,
and requeues unrelated or unsuccessful messages. It does not rerun OCR. This
recovery command is guarded to the isolated Arsene development services.

## Shared receipt progress in Grafana

Open [Receipt progress](https://grafana.idc.brownrook.net/d/home-budget-dev-progress).
Select **Environment: development or production**. The layout and queries stay the
same; every count filters the selected environment. The main view has four work
progress cards plus Database persistence and Needs attention cards. Queue
diagnostics and raw snapshots are collapsed by default. It refreshes every ten seconds
and shows the latest explicitly identified publication batch: total
confirmed requests, waiting (including retries), running, OCR cache completed, failed
and unknown. A heartbeat older than 90 seconds is unknown, not completed.
Results saved counts requests committed by the collector, including cache-only
results. All database receipts counts financial source documents; existing receipt
presence is not proof that this run saved its results. Broker queue depths are separate; collector
messages include individual OCR passes and must not be read as receipt counts.

The read-only reporter uses guarded `.env.dev` and `.env.k3s` connections and emits aggregate
snapshots to `.local-services/progress.log`. It never consumes or purges jobs.
Alloy forwards that log using the existing mTLS pipeline, preserving each snapshot's environment label. Production reads use read-only SQL transactions and HTTPS
RabbitMQ management GET requests; development queue inspection is passive AMQP.
Worker status/heartbeat observations come from existing Loki logs when workers
have no database credentials. Requests and committed completion records remain
the correlation keys. Missing or truncated observations remain explicit.
Both environments use the same snapshot fields and Grafana queries. Dashboard
values become unavailable after 45 seconds without a fresh snapshot.

```sh
make dev-progress-start
make dev-progress-status
# Stop only progress reporting; receipt processing continues:
make dev-progress-stop
```

The batch header shows its ID, start time in Winnipeg, and active/idle/historical
state, including **saving results** while OCR outputs await collector persistence.
Historical batches with missing completion observations show **Unknown**,
not zero completed. Needs attention separates whole-environment receipt import
failures, OCR dead letters, collector rejections, and unknown batch outcomes.

Every publisher run with selected work emits a structured `batch_started` log
with a fresh batch UUID, planned request count and queue. The same start event
is retained in PostgreSQL lineage; confirmed publications record that UUID and
carry it in their RabbitMQ headers. This covers normal imports, automatic
missing-cache repairs, explicit reprocessing and cache-only rebuilds. Retrying
an explicit `--request-id` batch preserves its identity. Empty publication runs
do not start a batch. A start event alone is not confirmation that jobs were
queued; unconfirmed members are shown as unknown/publication incomplete.
There is no inferred grouping of older requests without a recorded batch ID.

The progress LaunchAgent starts at login. Queue panels show ready messages across
the whole selected vhost, while batch counts deduplicate requests from durable
lineage events. Database presence does not prove a particular OCR attempt was
committed. Normal receipt imports without a batch ID affect the database totals;
the batch summary tracks cache-rebuild requests with a batch ID.

## Command interface

### Development receipt provenance

Development uses the same `home_budget_pipeline.receipt_graph.main` projector as
production's CronJob. Both launch `ledger receipts graph --all`. The normal
`receipts services start` installs workers, the collector and the graph schedule;
normal status, reload and stop commands include all three stages. To start just
the graph schedule without interrupting workers:

```bash
ledger --env-file .env.dev receipts services start --only graph
ledger --env-file .env.dev receipts services status --only graph
```

The agent projects at startup and every ten minutes, without overlapping its
scheduled invocations. A finished idle agent is normal; inspect its last exit
code and `.local-services/graph.log`. Worker and collector processing remains
independent of Neo4j availability. To request another scheduled run:

```bash
ledger --env-file .env.dev receipts services reload --only graph
```

For a targeted manual refresh, avoid overlapping the scheduled projector:

```bash
ledger --env-file .env.dev receipts graph --sha SOURCE_SHA256
```

These commands update only the derived graph. They do not rerun OCR or edit
receipt accounting records. The authenticated Provenance page compares retained
OCR readings by run and pass from exact Neo4j snapshot memberships, including
`provenance.lines` when `extracted_text` is absent. It identifies missing text
and projection timestamps explicitly. The selected base and coverage are not
accuracy measurements. The comparison UI and API are shared by both environments.

Alloy's native configuration collects `graph.log` with `environment=development`
and `app=receipt-graph`. Existing Alloy instances must reload that configuration
after this change before those scheduled-projector logs appear in Loki.

Matching source paths and execution flow do not establish runtime parity:
compare the deployed commit, package/engine/model versions, enabled engines and
configuration against development before attributing differing results to OCR.
Platform acceleration and resource limits must also be recorded. A local change
is not present in production until its image has been built and deployed.

### Cross-pass card and transaction date evidence

Fresh and cached extraction compare card and transaction date/time readings from
retained successful OCR passes. Card numbers require a masked tail in a bounded
payment block; product, address and loyalty rows stop that search. Dates retain
their purchase/payment/print purpose. Conflicting dates at the strongest purpose
remain unknown and require review; repeated passes do not vote away a conflict.
An observed full year can resolve a single-character year disagreement when it
agrees with a separately printed short-year date in the same original pass.
All observed short dates must agree, as must the month/day and available clock
times. This uses separate printed evidence rather than a majority of OCR passes;
other conflicts remain in review. Raw engine metadata is excluded from readings.
Conflicting times on one agreed date preserve the date and require time review.
This field-level resolution currently covers card last-four and transaction
date/time; item descriptions and amounts still use the existing line consensus.

Store extraction retains a complete printed branch header separately from the
merchant brand. A separate optional store address reads a numbered street from
that header, stopping before customer/billing/shipping, loyalty and totals sections.
Successful retained first-page readings can supply a missing header. Contradictory
alternative headers remain unresolved. Store/address extraction is shared by fresh
and cached processing and audited identity refresh; the receipt detail displays
the address separately. Original receipt text is preserved.

Decisions retain policy, candidate values and pass/line references in receipt
evidence. Graph projection exposes the latest stored extraction's field decisions
and links them to available OCR passes. Older records have no invented decisions.
Source text and original OCR observations remain unchanged.
An explicit unknown extraction date also clears a stale OCR-derived accounting
timestamp during normal persistence; audited date corrections remain protected.
Receipt display, list sorting/search and purchase-month filtering honor that
unknown instead of falling back to an older accounting date or filename.

Publisher and graph-projector JSON output includes UTC timestamps and explicit
INFO/ERROR severity. Failed projections retain ERROR severity. Existing historical
logs are not relabeled, and these source changes do not classify every third-party
library log. Native workers load the logging change on reload; scheduled graph
invocations load it on their next start.

Result messages can now carry optional field-decision and store-address evidence. Upgrade/reload
collectors before workers or cache-reprocessing publishers emit these messages;
older collectors reject unknown receipt fields. New collectors accept retained
older messages without this optional field. Production Argo CD applies dependencies
in wave zero, collectors in wave one and workers in wave two, waiting for healthy
collectors before updating workers. In native development, begin with:

```sh
ledger --env-file .env.dev receipts services reload --only collector
```

Verify that collector restarted before publishing a cache-only re-extraction with
`ledger --env-file .env.dev receipts reprocess SOURCE_REFERENCE --use-ocr-cache`.
That command uses retained OCR; it does not run OCR again. Applying a rule change
does not itself refresh previously persisted financial fields or graph snapshots.

Use `make` for software builds, tests, documentation, and infrastructure setup.
Use `ledger` for application operations: processing receipts, maintaining caches,
rebuilding application databases, and controlling receipt workers and collectors.
Existing Make operation targets remain compatibility commands; new instructions
use Ledger. Activate the virtual environment once with `source .venv/bin/activate`,
or replace `ledger` below with `.venv/bin/ledger`.

Select settings explicitly with `ledger --env-file .env.dev ...`. Place
`--env-file` before the application command. Without it, Ledger uses the existing
process environment; it never silently selects development or production settings.
Native service controls always use this repository's `.env.dev`.
Run `ledger --env-file .env.dev web serve` for foreground native development with
code reload. `ledger --env-file .env.dev web services ...` controls the optional
Mac LaunchAgent, subject to the permission limitation below.

Hostnames do not define an environment. Current endpoints are:

| Environment | PostgreSQL endpoint | Database | Settings |
| --- | --- | --- | --- |
| Isolated Arsene development | `arsene.brownrook.net:15432` | `home_budget_dev` | `.env.dev` |
| Isolated Arsene test | `arsene.brownrook.net:15432` | `home_budget_test` | `.env.dev` |
| Production / K3s | `postgres.brownrook.net:5432` | `home_budget` | `.env.k3s` / workload runtime |

`database rebuild --target arsene-dev` means the isolated development service,
not production. Database rebuild has no production target. Its existing guards
validate endpoint, database role, connected identity, development marker and
confirmation for Arsene operations. `--env-file` loads settings; it does not by
itself certify those settings as development. General processing commands act on
the selected runtime, so use the intended settings and run Kubernetes receipt
commands inside their configured workload; production cache paths are pod paths.
Do not use an Arsene hostname alone to decide whether a command is production.

| Application task | Command (after `ledger --env-file .env.dev`) |
| --- | --- |
| Start / stop / inspect / follow local services | `receipts services start` / `stop` / `status` / `logs` |
| Process eligible receipts and replace extraction when caches are missing | `receipts process --verbose` |
| Force fresh OCR and replace database extraction for every source | `receipts process --refresh-ocr-cache --verbose` |
| Empty the local cache, retaining old outputs privately | `ocr-cache clean --local` |
| Recreate missing cache files, preserving saved extraction | `ocr-cache rebuild --missing-only --verbose` |
| Delete and recreate Arsene development application schemas | `database rebuild --target arsene-dev --confirm home_budget_dev` |

Cache clean requires the isolated Arsene development database/broker settings
and stops receipt services and moves the old cache to
`.validation/cache-backups/`, with a private manifest of file hashes. It creates
an empty cache at the configured repository `.ocr_cache` or `ocr-cache` path,
and leaves services stopped. It preserves the database and queued jobs.
Start services explicitly before queueing a rebuild. Database rebuild does not manage workers; stop them first. Neither operation
purges RabbitMQ; existing jobs can resume.
Do not clean during an active refresh unless you intend to interrupt it.

For a fresh cache while keeping database extraction unchanged:

```bash
ledger --env-file .env.dev ocr-cache clean --local
ledger --env-file .env.dev receipts services start
ledger --env-file .env.dev ocr-cache rebuild --missing-only --verbose
ledger --env-file .env.dev receipts services logs
```

Use `receipts process --verbose` instead of `ocr-cache rebuild` to import into an
empty database or replace extraction for receipts with missing caches. Queue
publication is not completion; workers run OCR and the collector commits results.
For a scoped review alongside an existing backlog, pass the same
`--queue-prefix receipts.review.v1` to `receipts process` and a foreground
`receipts consume` command. This uses separate work/retry/dead queues in the
selected development vhost while retaining the normal result collector and
database. Existing default workers continue consuming `receipts.v1`.
Use matching source roots and cache paths for the publisher and review consumer;
retain source-folder paths when staging an October-only input set. A normal
import reuses a matching cache; omit `--refresh-ocr-cache` when inspecting saved
OCR. Reconstructed text-only caches must identify their source and missing
page geometry/pass history; they are not evidence of a fresh OCR run.

Configure `RECEIPT_SOURCE_ROOT` for the scanned originals (for example,
`raw/scanned`) and `ELECTRONIC_RECEIPT_SOURCE_ROOT` for electronic originals
(`raw/electronic`). The normal `ledger --env-file .env.dev receipts process`
command discovers both roots and publishes them to the same worker queue.
Workers resolve both roots directly; no staging copies or separate electronic
importer are required. Both configured directories must be available before
publication, so a missing share cannot silently omit receipts.

Existing scanned references such as `2026-10-31/file.pdf` stay unchanged when
moving the dated folders out of `inbox`; update the scanned root setting and
restart receipt and web services after such a move. Electronic references use
`electronic/2026-10-27/file.pdf`. Cache keys, reprocess/cache rebuild commands,
receipt history and the GUI retain those identities. Configured roots must be
separate directories; `electronic/` is reserved in the shared namespace.
An explicitly supplied different review root remains scoped to that directory.
For a month review, select by source-folder month rather than a purchase date
guessed by OCR. The collector retains the electronic evidence type and the GUI
resolves originals against the corresponding configured root.
Count source documents separately from canonical purchases: multiple documents
may support one expense. Uncertain matches remain separate purchases; they do not wait for duplicate review.

Normal `receipts process`/`receipts publish` intake checks durable publication
records as well as completed extraction. Its summary reports `skipped_inflight`
for the same work already reserved, queued, running, retrying or awaiting result
persistence. Normal publishers serialize their discovery/publication decisions;
rerunning intake does not create another copy of the same pending job. Queue
namespaces remain independent. This guard does not remove previously queued
duplicates or change RabbitMQ's at-least-once delivery behavior.

A reservation is committed before publishing to RabbitMQ. If publication or its
confirmation is interrupted, inspect processing/queue status before explicitly
recovering: `receipts retry SOURCE_REFERENCE` resets a known failed/interrupted
ingest attempt and releases its old reservations atomically. If publication
stopped before an ingest attempt existed, use `receipts reprocess SOURCE_REFERENCE`
after verifying that no worker is handling it. Explicit reprocess/refresh commands
request fresh work and bypass normal intake suppression; do not use them merely
to check progress. Reservations do not expire automatically during long OCR runs.

The Receipt processing page shows database records, including historical states,
and is not a count of files in the cache or completion of a specific refresh batch.
Receipt detail pages and their API additionally check the current canonical item
and header allocation. A saved `complete` extraction displays as `review` when
those checks fail; the saved status remains available as
`stored_extraction_status`. Passing allocation checks does not promote a saved
review/unreadable state or verify merchant/product names and categories. The allocation
panel and API share the same current assessment without rewriting OCR history.

OCR selection also checks the observed header and item arithmetic before using
text volume or resolution to choose a base pass. Confidence and agreement between
merchant readings help distinguish alternatives; an inferred tax amount does not
count as independent header evidence. Cross-pass line matching cannot replace a
coherent base header with different numeric readings. Fresh pass/cache metadata
records the selection policy and observed confidence.

The parser associates adjacent standalone subtotal/tax/total labels with their
amounts and short numeric product codes with their following price column.
Payment amounts are excluded from product rows. Printed GST and provincial tax
components are retained separately when they reconcile to the combined tax.
Ambiguous prices remain missing or mismatched and require review; the parser
does not copy a price from another item to make an allocation balance.
Existing cache hits retain their recorded consensus; selection-policy changes
apply when fresh OCR is generated. Retained pass observations can be replayed
read-only to compare policies independently of any manually corrected ledger
fields. Such a replay is validation evidence, not a database correction or a new
OCR run.
When retained alternate OCR readings exist, a merchant supported by only one
reading requires review. The field-coverage confidence score alone cannot make
it complete. The collector also reruns current validation before accepting a
worker's `complete` label, retaining the original event and any worker warnings.
To load parser changes without interrupting an in-progress OCR receipt, use
`ledger --env-file .env.dev receipts services reload`. Consumers finish their
current delivery and ACK before exiting; their KeepAlive LaunchAgents then start
fresh interpreters. The command requests the reload; use service status/logs to
verify that each process has restarted.

## Provision and configure Arsene development

The infrastructure repository owns the `development_backends` Ansible role and
its playbook. Review its `runbooks/development-backends.md` before provisioning.
Keep the existing `.dev-backend/secrets.yml`; generating credentials again is
not a password rotation procedure.

Once the isolated services are healthy, preview and apply the connection update:

```bash
ledger development configure
ledger development configure --apply
ledger --env-file .env.dev development check
ledger --env-file .env.dev development bootstrap
ledger --env-file .env.dev development bootstrap --test
```

Configure preserves HTTPS/Entra settings and saves the original `.env.dev` once
as `.env.dev.before-arsene`. Check verifies dedicated development/test identities,
connectivity and graph reachability. Bootstrap refuses initialized databases;
use migrations for existing schemas. An intentional reset uses
`ledger --env-file .env.dev database rebuild --target arsene-dev --confirm home_budget_dev`.
Start/restart the web and receipt services only after the new backends pass checks.
Native launch wrappers reject non-development endpoints before starting Python.
Pending jobs in the old Mac broker remain there and are not automatically copied;
retain the old database, broker and cache evidence until their disposition is reviewed.

## Services and ports

| Component | Local runtime | Address |
| --- | --- | --- |
| Development PostgreSQL | Arsene Podman service | `arsene.brownrook.net:15432` |
| Development RabbitMQ | Arsene Podman service | `arsene.brownrook.net:15673` |
| RabbitMQ Management | Arsene development management | `http://arsene.brownrook.net:15674` |
| Caddy | Colima container; HTTPS entry point | `https://ledger-dev.brownrook.net` |
| OAuth2 Proxy | Colima container; Microsoft Entra sign-in | Behind Caddy |
| Ledger | Python process with automatic code reload | Port `8080`, behind the proxies |
| OCR worker and result collector | Per-user macOS LaunchAgents | Arsene development RabbitMQ queues |

Caddy provides HTTPS. OAuth2 Proxy handles sign-in and forwards authenticated
requests to Ledger. Ledger and the collector use the isolated Arsene development PostgreSQL.
The local stack no longer runs a PostgreSQL container or uses
`.local-postgres/runtime.env`.

## One-time setup

Install the project into its virtual environment:

```bash
source .venv/bin/activate
python -m pip install -e '.[dev,db,docs]'
```

Configure `.env.dev` from `.env.dev.example` using the dedicated Arsene development
credentials. The example uses PostgreSQL port 15432, RabbitMQ port 15673 and
separate development/test databases and vhosts. Keep secrets outside Git.
Use `.ocr_cache` on the Mac for `HOME_BUDGET_OCR_CACHE`; local cache storage does
not mean the database runs locally. Preserve local HTTPS/Entra settings.
Provision and verify the backend using KAN-137's infrastructure workflow before
switching active application connections. Retain the native database and queued
jobs until migration has been validated; do not silently redirect pending work.

Colima remains on the Mac for authentication only:

```bash
brew services start colima
```

Initialize the isolated Arsene development database only after its services have
been provisioned and `.env.dev` has been configured and checked using the KAN-137
backend workflow. Do not create another native Mac application database.

An intentional development reset uses:

```bash
ledger --env-file .env.dev receipts services stop
ledger --env-file .env.dev database rebuild --target arsene-dev --confirm home_budget_dev
```

This deletes application schemas and data only after the existing development
guards verify the dedicated Arsene endpoint, role, database and environment
marker. Source receipt files and caches remain. Queued jobs remain and may
repopulate the database after services restart. `arsene-test` selects the separate
`home_budget_test` database and requires `--confirm home_budget_test`.

For Entra sign-in, configure the values in `.env.dev`, add
`127.0.0.1 ledger-dev.brownrook.net` to `/etc/hosts`, and register
`https://ledger-dev.brownrook.net/ledger/oauth2/callback` as an Entra redirect URI.
Then start the proxies and trust Caddy's local certificate authority:

```bash
make dev-up
make dev-cert-install
```

Certificate installation requires the Mac administrator password. It is needed
only once while the Caddy certificate volume is retained. Restart the browser
after installation. See [network access](private-networking.md) for the proxy
and identity boundaries.

## Daily startup

Normally the infrastructure stays running. Check it with:

```bash
colima status
docker ps
ledger --env-file .env.dev receipts services status
```

The legacy Mac services run independently of Colima. Under the agreed
architecture PostgreSQL and RabbitMQ run on Arsene. Caddy and OAuth2 Proxy use
`restart: unless-stopped`. Run `make dev-up` if those containers are stopped or
their configuration changes; it is not required for each editing session.

Enable Ledger as a background service once:

```bash
ledger --env-file .env.dev web services start
```

The per-user LaunchAgent `com.brownrook.home-budget.web` starts at login and
restarts after the process exits. Source changes still reload automatically.
It runs while the Mac is awake and the user is logged in; sleep and shutdown
make this local development site unavailable. Caddy and OAuth2 Proxy still
require Colima. No terminal needs to remain open.

Use `ledger --env-file .env.dev web services status` to inspect it, `ledger --env-file .env.dev web services logs` to follow its log,
and `ledger --env-file .env.dev web services restart` after changing `.env.dev`. `ledger --env-file .env.dev web services stop` stops
the service and disables automatic startup. These commands leave receipt workers
and the collector alone.

For a foreground debugging session, stop the background service first, then
start Ledger from the working tree:

```bash
ledger --env-file .env.dev web serve
```

Leave that terminal open. Source changes reload automatically. Open
`https://ledger-dev.brownrook.net/ledger/receipts`. A proxy message saying it cannot
connect to the upstream server usually means Ledger is not running; check:

```bash
curl http://localhost:8080/ledger/health
```

## macOS Local Network permission and foreground operation

macOS applies Local Network privacy differently to LaunchAgents and Terminal
processes. The web service builds a small signed app executable that embeds the
virtual environment's Python framework, so the agent can be assigned its own
Local Network permission. This requires the macOS command-line developer tools
and the Python framework headers. If macOS asks, allow **Ledger Web Agent** to
access the local network. The agent uses the existing `.env.dev` configuration
and the local HTTPS/Entra proxy. If access fails, foreground operation remains
available; see [Apple TN3179](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy).

Receipt worker and collector LaunchAgents use the existing Python executable;
their background LAN connectivity is not yet verified on this Mac.

Use separate terminals when background agents are affected:

```bash
ledger --env-file .env.dev web services stop
ledger --env-file .env.dev web serve
```

For receipt work, `ledger --env-file .env.dev receipts consume` runs a foreground
worker, and `ledger --env-file .env.dev receipts collect` runs the collector in
another terminal. Both use the explicit Arsene development settings. Keep these
terminals open while processing. Do not start background duplicates.

Replay retained graph evidence without model/search calls:

```bash
ledger --env-file .env.dev development replay --evidence /private/path/evidence.jsonl --output /private/path/report.json
```

The report distinguishes native RSS from actual Linux cgroup limits when run
under a capped Linux validation service. A fixture with no collaboration runs
cannot validate historical run selection or model recommendation provenance.

## Process receipts in the background

Enable the OCR worker and result collector once:

```bash
ledger --env-file .env.dev receipts services start
ledger --env-file .env.dev receipts services status
```

These LaunchAgents start at login, restart on exit, and read `.env.dev` whenever
they start. They do not require open terminals. Do not also launch duplicate
foreground workers or collectors unless you deliberately want extra consumers.

Queue receipts from one terminal:

```bash
ledger --env-file .env.dev receipts process --verbose
```

The publisher exits after confirmed queue publication. The worker reads the
receipts and uses valid cached OCR when available; the collector saves results
to PostgreSQL. The current Mac OCR installation uses the CPU. Product enrichment
and remote Qwen inference are separate stages.

Choose the number of background OCR workers and threads per worker:

```sh
ledger --env-file .env.dev receipts services restart --workers 2 --ocr-threads 4
ledger --env-file .env.dev receipts services status
```

This starts two independent RabbitMQ consumers and one collector. Each worker
handles one receipt at a time. `OCR_THREADS=4` sets PaddleOCR inference threads and BLAS thread limits to four.
The worker keeps `OMP_NUM_THREADS=1` for Paddle compatibility; each Tesseract
child gets `OMP_NUM_THREADS=4` and `OMP_THREAD_LIMIT=4`. Actual CPU use depends
on the OCR stage and cache hits. Worker count and thread settings are saved in
`.local-services/receipt-services.json`, so subsequent starts and telemetry
restarts retain them. Omitting settings on a fresh installation starts one
worker with the engines' default thread settings.

To reduce concurrency again:

```sh
ledger --env-file .env.dev receipts services restart --workers 1
```

Extra worker agents are stopped and removed. RabbitMQ redelivers unacknowledged
work if a worker is stopped during processing. `make test-receipts` publishes
test receipts; it does not configure worker concurrency.

Manage the background services with:

| Command | Effect |
| --- | --- |
| `ledger --env-file .env.dev receipts services status` | Show worker and collector process status. |
| `ledger --env-file .env.dev receipts services logs` | Follow all worker and collector log files; Ctrl+C stops only the viewer. |
| `ledger --env-file .env.dev receipts services restart` | Restart all worker and collector services, reloading `.env.dev` and code. |
| `ledger --env-file .env.dev receipts services stop` | Stop all worker and collector services and disable startup at login. |
| `ledger --env-file .env.dev receipts services start` | Enable and start worker and collector services; safe to repeat. |

The agents are installed under `~/Library/LaunchAgents/` with labels
`com.brownrook.home-budget.worker`, `com.brownrook.home-budget.worker-2`
(and subsequent workers), and `com.brownrook.home-budget.collector`.
Logs live in `.local-services/worker.log`, `.local-services/worker-2.log`
(and subsequent worker logs), and `.local-services/collector.log`. Alloy
discovers all `worker*.log` files, so the same Grafana query covers every worker.

## Send local logs and OpenTelemetry to Grafana

Install a native Alloy agent once:

```sh
brew install grafana-alloy
```

The agent sends directly across the LAN to
`monitoring.idc.brownrook.net:3100` (Loki logs) and `:4317` (OTLP traces and
metrics). Both connections require client certificates and verify the server
certificate. No SSH tunnel is used. Applications export to Alloy over loopback using OTLP HTTP/protobuf on
`127.0.0.1:4318`. This avoids gRPC fork interactions when OCR launches child
processes. Alloy forwards OTLP over verified mTLS to the monitoring server.
The monitoring Alloy routes traces to Tempo and metrics to Prometheus.

The Loki and OTLP monitoring firewall allowlists permit the trusted LAN
`192.168.2.0/24`. Client certificates remain required, and changing m4pro's
address within this subnet does not require a firewall update.
Apply the firewall policy from the repository root. These commands prompt for
the **monitoring host's sudo password**, and need no Grafana password:

```sh
ANSIBLE_CONFIG=ops/monitoring/ansible.cfg ansible-playbook \
  -i ops/monitoring/inventory/production.yml ops/monitoring/site.yml \
  --tags monitoring_firewall --ask-become-pass --check --diff
ANSIBLE_CONFIG=ops/monitoring/ansible.cfg ansible-playbook \
  -i ops/monitoring/inventory/production.yml ops/monitoring/site.yml \
  --tags monitoring_firewall --ask-become-pass
```

Set `MONITORING_PKI_DIR` in `.env.monitoring` to the local Brown Rook PKI
directory. The installer copies the CA and existing Loki/OTLP client
certificates and keys into the ignored, private `.local-services/telemetry/tls/`
directory. It validates the Alloy configuration, enables structured logs and
OpenTelemetry in `.env.dev`, and restarts the worker and collector:

```sh
make dev-telemetry-start
make dev-telemetry-status
make dev-telemetry-logs
```

Alloy runs as `com.brownrook.home-budget.alloy`, starts at login, and restarts
after failure. `make dev-telemetry-restart` reloads settings and copies renewed
certificates. `make dev-telemetry-stop` disables Alloy startup and turns off
application telemetry; the worker and collector continue processing.

If only the agent was removed or stopped while application telemetry remains
enabled, `make dev-telemetry-resume` restores Alloy using its retained configuration
and certificates without restarting receipt workers or changing `.env.dev`.
Foreground Ledger commands share a `ledger.command` trace across their start,
batch events and completion/failure logs. The command span is exported after it
ends; telemetry disabled or exporter outages do not block receipt processing.

In [Grafana Explore](https://grafana.idc.brownrook.net/explore), choose **loki**,
set the time range to **Last 1 hour**, and run:

```logql
{environment="development", host="m4pro", collection="local-file"}
```

Filter for a receipt filename or message ID:

```logql
{environment="development", host="m4pro", collection="local-file"} |= "20260214_sobeys_363_95.pdf"
```

This query includes OCR workers, the collector, enrichment, receipt publishing,
other Ledger CLI commands, the local web server, and Alloy itself. Enrichment
and CLI output remains visible in the terminal and is also captured to private
log files when `HOME_BUDGET_LOCAL_LOG_DIR` is configured by the telemetry
installer. Enrichment logs identify the receipt, selected items, per-item
progress, search/AI stages, completion, and failures. Restart `ledger --env-file .env.dev web serve`
once to enable capture of web access and error logs after updating the wrapper.
Production Kubernetes queries do not select local runs.

To graph fresh OCR receipts per minute, averaged over five minutes:

```logql
sum(
  count_over_time(
    {environment="development", host="m4pro", app="receipt-worker"}
    |~ `status=(review_)?results_published\b`
    |= "cache_hit=false"
    [5m]
  )
) / 5
```

Use query type **Range** for a graph or **Instant** for the current rate.
The completion log records the parser's actual `cache_hit` outcome, including
cache reuse during retries. A receipt is counted only after its OCR results
have been published successfully; this is not the collector's database commit.
Review-required receipts are included. Cached completions, cache-only rebuilds,
and older logs without this field are excluded. Restart receipt services once
after updating the code to emit the flag; existing log history is unchanged.

To see enrichment only:

```logql
{environment="development", host="m4pro", app="product-enrichment"}
```

Command logs cover future runs after sourcing the updated `.env.dev`; output
from commands run before forwarding was enabled is not recovered. OpenTelemetry resources use `deployment.environment.name=development`
and the Mac's host name; service names distinguish the worker and collector.
See [receipt OpenTelemetry](opentelemetry.md) for the backend dashboards.

Check `make dev-telemetry-logs` for export failures when Grafana is empty.
An agent being running does not prove that the firewall permits delivery.

## Find receipts and enrich products

On **Receipts**, use **Search receipts** to search all pages by merchant, date,
total, filename, expense ID, or item description. For example,
`Sobeys 2026-02-14` or `363.95` can find a purchase without knowing its expense
number. Click any column heading to toggle ascending and descending order.
Search and sorting remain applied across pages.

Refresh to update the **Processing** column. The UI does not yet stream logs or
automatically refresh progress. See the [user guide](user-guide.md) for status
meanings and OCR provenance.

**Not enriched** and **Awaiting product identification** concern product
descriptions, not OCR progress. After importing a receipt, run enrichment for
its local expense ID with a configured `BRAVE_SEARCH_API_KEY`:

```bash
ledger receipts enrich --receipt EXPENSE_ID --write-db
```

Replace `EXPENSE_ID` with the number shown in the local UI. This is the automatic
enrichment path; the separate collaborative workflow saves recommendations for
human review. A Brave HTTP 402 with `USAGE_LIMIT_EXCEEDED` requires resolving the
API plan allowance or loading a key for an available plan before retrying.

## Run integration tests safely

`make test-db` rebuilds the disposable `home_budget_test` schema on Arsene, then
runs integration tests with the dedicated test database role and test broker
vhost. `make test-rabbit` uses the same isolated services. Both verify the actual
database identity before use and remove inherited PostgreSQL connection overrides.
They do not use the shared development Neo4j: graph integration tests requiring
a separate test graph are skipped unless run separately against an isolated graph.

Direct pytest integration runs require an explicit `TEST_DATABASE_URL` and do not
create or reset any database automatically. Use `make test-db` for the supported
Mac workflow, or provision a disposable service explicitly in CI.

## Build, test, and merge

Run affected unit tests while editing, then use `make check-local` before
publishing a completed change. It runs the unit suite, builds a wheel, and builds
the documentation with strict validation.

Integration tests use the disposable `home_budget_test` database. Use a separate
test broker, such as `compose.queue-test.yaml` on port 5673, and set
`TEST_RABBITMQ_URL` explicitly. Do not alias it to the development `RABBITMQ_URL`.
Tests can leave synthetic receipts such as `OCR-GARBAGE` in their test database;
the Ledger UI should use `home_budget` instead.

Open a pull request when the change is ready. CI runs integration checks; merging
to `main` triggers the image build and GitOps image update. See the
[operations runbook](operations-runbook.md) for test and deployment commands.

To enrich only the first five items on the Sobeys test receipt:

```sh
ledger receipts enrich \
  --receipt '2026-02-14/20260214_sobeys_363_95.pdf' \
  --limit 5 --write-db
```

`--limit` selects the first N items ordered by database item ID (default: 100).
Already accepted items in that selection may be skipped; later receipt items
are not substituted. This limits product enrichment, while OCR still processes
the whole receipt. Omit `--write-db` to preview enrichment results.

## See receipts processing in parallel

The receipts/min chart counts completion events. Use the **Receipt processing
 overlap by worker** state timeline in **Home Budget Receipt Telemetry** to
see actual processing activity instead. Each worker/receipt has its own row;
coloured intervals that overlap indicate parallel processing. Workers emit
activity at start, every 15 seconds while processing, and at completion or
handled failure. The signal expires after 30 seconds if a worker stops abruptly.
The visualization is sampled, so short cached jobs can be missed and interval
edges can differ from exact start/end timestamps. Restart receipt services to
load the signals. Apply the monitoring playbook to update the provisioned panel:

```bash
ledger --env-file .env.dev receipts services restart
ANSIBLE_CONFIG=ops/monitoring/ansible.cfg ansible-playbook \
  -i ops/monitoring/inventory/production.yml ops/monitoring/site.yml \
  --ask-become-pass
```

For exact recorded attempt times, PostgreSQL already retains independent start
and terminal events in `lineage.receipt_events`. No worker restart is needed
for this report:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
  -f sql/reports/receipt_processing_timeline.sql
```

If this tries port `5433`, your shell still has another database URL loaded.
Run the report against native development PostgreSQL explicitly:

```bash
psql 'postgresql://paul@127.0.0.1:5432/home_budget' -v ON_ERROR_STOP=1 \
  -f sql/reports/receipt_processing_timeline.sql
```

The report covers attempts started within the past 24 hours and lists receipt
filename, worker host/PID, start, finish, elapsed minutes, status, and attempt ID.
Retries remain separate attempts even for the same filename. Overlapping
start/finish intervals on different workers show concurrency. A null finish
means no terminal event was recorded, not proof that the worker is still alive.
Heartbeats are also retained in PostgreSQL under the same attempt ID as the
start/end events and live logs. The report adds `last_seen_at`, `live_state`,
and `cache_hit`: an unfinished attempt with activity in the last 45 seconds is
`processing`; older activity is `heartbeat_stale`. Heartbeats do not replace the
recorded outcome. Cache use is nullable for older completion events. Restart
receipt services to enable heartbeat persistence; existing recorded intervals
remain available without a restart.
Elapsed time for unfinished attempts is measured to the report time. The
terminal event measures worker result publication or failure, not the collector's
later database commit. Missing lineage events cannot be reconstructed by this
report. No PostgreSQL datasource is added to Grafana by this change; the
provisioned activity timeline uses Loki.

### Legacy Mac PostgreSQL monitoring (superseded by KAN-137)

The following native PostgreSQL/mDNS setup documents the old Mac backend. Do not
apply it as part of the Arsene development migration; it is retained for legacy
rollback/reference only.

#### Prepare PostgreSQL TLS for a Grafana connection

Grafana is suitable for operational reports such as worker overlap, throughput,
and failures. The Ledger UI should expose individual receipt status and history
with links to the associated expenses. The recorded processing attempts can
support both views. A Grafana PostgreSQL connection needs a dedicated read-only
role and a verified TLS server certificate before enabling LAN access.

Prepare a separate server key and CSR on m4pro, using its LAN hostname:

```bash
make dev-postgres-tls-prepare POSTGRES_HOST=m4pro.local
```

The helper creates an ignored, private `.local-services/postgres/tls/` directory
and refuses to overwrite an existing key or request. Keep `server.key` on m4pro.
It prepares `DNS:m4pro.local` in the CSR and a GnuTLS signing template; it does
not sign a certificate or change PostgreSQL. The hostname is independent of
the Mac's DHCP address. Monitoring must resolve it through mDNS; see the
"Resolve Mac hostnames on the LAN" section in `ops/monitoring/README.md`.
Grafana's datasource must use `m4pro.local:5432` and pass its connection health
check. A successful `getent` lookup alone does not verify Grafana's resolver.

The default `POSTGRES_HOST` is `m4pro.local`. An explicit IPv4 address is also
supported and produces an IP SAN instead; the older `POSTGRES_LAN_IP` option
continues to work. An IP certificate requires a stable address. If you already
prepared an IP-only CSR, the helper will refuse to overwrite it. Prepare the
hostname identity in a separate directory:

```bash
bash scripts/prepare_receipt_postgres_tls.sh m4pro.local \
  .local-services/postgres/tls-hostname
```

Use that directory for the signing and verification steps below when applicable.

Sign `server.csr` using the Brown Rook Intermediate CA ceremony described in
[the certificate instructions](opentelemetry.md#issue-or-rotate-telemetry-certificates),
substituting the prepared `server.tmpl` and `server.csr` for the telemetry leaf
inputs. Save the issued leaf as `server.crt` in the same directory, then build
the server chain:

```bash
cat .local-services/postgres/tls/server.crt \
  "$HOME/brownrook-ca/intermediate/intermediate_ca.crt" \
  > .local-services/postgres/tls/server.fullchain.crt
openssl verify -purpose sslserver -verify_hostname m4pro.local \
  -CAfile "$HOME/brownrook-ca/root/root_ca.crt" \
  -untrusted "$HOME/brownrook-ca/intermediate/intermediate_ca.crt" \
  .local-services/postgres/tls/server.crt
```

These are preparation steps. PostgreSQL LAN access and the Grafana PostgreSQL
datasource still need to be configured after the signed certificate is ready.

When the signed identity is in `~/brownrook-ca/leafs/m4pro-postgres/`, with
`m4pro-postgres.crt`, `m4pro-postgres.fullchain.crt`, and its matching `server.key`,
check and configure the native PostgreSQL service:

```bash
make dev-postgres-grafana-check
make dev-postgres-grafana-apply
brew services restart postgresql@18
```

The restart briefly disconnects existing database clients, so choose an
appropriate time during receipt processing. The check command reads `.env.dev`
directly and requires the local `home_budget` database on port 5432. It verifies
the CA chain, server purpose, hostname, lifetime, matching key, and full chain.
Apply creates `grafana_receipt_reader` with SELECT access to a projected
`lineage.receipt_processing_attempts` view covering the last 24 hours. It rejects
existing elevated reader privileges and checks that other application tables
are inaccessible. A private generated password is retained in
`.local-services/postgres/grafana-reader.password`; it is never printed.

Apply enables TLS and the IPv4 listener. The managed HBA block allows the reader
only from monitoring (`192.168.2.202/32`) with TLS and SCRAM authentication, and
rejects that account from other network addresses. Existing native authentication
rules are preserved. The helper does not restart PostgreSQL or receipt workers.

The Grafana datasource remains a separate configuration step: use
`m4pro.local:5432`, database `home_budget`, user `grafana_receipt_reader`, the
private reader password, and TLS `verify-full` with the Brown Rook root CA.
Query the projected view rather than raw receipt or expense tables. Test the
connection from Grafana after the PostgreSQL restart.

## Correcting item allocations

On **Receipts**, select **Purchase month** to limit results to displayed receipt
dates in that calendar month. Missing dates are excluded while a month is selected.
The month stays selected when sorting or paging. An exact `YYYY-MM` search from
an older link selects that purchase month automatically. Free-text search also
matches source filenames/folders; use Receipt processing's source-month selector
when reviewing an inbox batch rather than purchases in a calendar month.

For a date-only OCR error, use the original document's local timestamp:

```bash
ledger --env-file .env.dev receipts correct-date SOURCE_SHA256 --transaction-datetime ISO_LOCAL_DATETIME --reason "Verified against original"
ledger --env-file .env.dev receipts correct-date SOURCE_SHA256 --transaction-datetime ISO_LOCAL_DATETIME --reason "Verified against original" --expected-version PREVIEW_VERSION --apply
```

The first command previews the change. Applying requires its version, writes an
atomic before/after audit and date feedback, and updates linked accounting dates
when present. Unlinked evidence can also be corrected. Original OCR, amounts and
categories are retained. Verified dates survive later receipt imports.

The receipt page shows item and header reconciliation separately. A balanced
receipt total can still require item allocation review. Open **Correct allocations
against the original receipt** to review purchase names, net amounts, subtotal
and additional taxes. Record tax already included in prices separately. Supply
a correction reason; saving requires the original receipt total to reconcile.
Product/category review remains a separate step.

For an operator workflow, keep the correction JSON outside tracked source:

```bash
ledger --env-file .env.dev receipts correct-allocation SOURCE_SHA256 --plan /private/path/plan.json
ledger --env-file .env.dev receipts correct-allocation SOURCE_SHA256 --plan /private/path/plan.json --apply
```

The plan contains `merchant`, `subtotal`, `gst`, `pst`, `included_tax`, `reason`
and `items` (each with `item_name`, `line_total` and an existing `id`, or no `id`
for a new purchase). Add the preview's `version` as `expected_version` before
applying. A concurrent change requires a fresh review and preview. Corrections
retain the receipt total/identity and original OCR evidence, write before/after
audit snapshots, and protect existing reviewed items and their history from
deletion. Later scanned imports preserve verified canonical allocations.

## Review duplicate receipt evidence

Receipt date extraction uses the same purpose rules for direct and cached imports.
An explicit transaction, purchase, sale, invoice or order date takes precedence,
followed by a service/completion date, then a payment date. Print/reprint,
delivery, received, due and policy dates describe the document or other events
and do not determine the purchase month. Labels can share a line or precede
their date on the next line; the date format and document order do not override
the purpose. Conflicting dates at the strongest explicit purpose remain unknown.
A filename date cannot fill a missing or conflicting labeled date.

Existing stored dates are not rewritten by a parser update. Review the original
document and use the versioned `ledger --env-file .env.dev receipts correct-date`
preview/apply command for a date-only correction, preserving OCR and allocations.

For an existing database, `ledger --env-file .env.dev database setup` adds the
duplicate tables without rebuilding receipt history. Fresh bootstrap and CI load
the same idempotent schema.

Imports record duplicate candidates without creating another purchase when a
plausible evidence match needs review. A single unambiguous exact match with a matching receipt identifier containing
at least six digits and an observed time can link to an existing expense
automatically; weaker matches require a human decision.
Rejected pairs remain rejected, and normal reimports preserve existing links.
The evidence-linking confirm action does not merge already separate purchases;
use the explicit purchase merge preview below for that case.

Use evidence IDs from the Duplicates page, rather than confusing them with
expense IDs. Preview a decision, then repeat with `--apply --expected-version`
and the version returned by the preview:

```bash
ledger --env-file .env.dev receipts duplicates list
ledger --env-file .env.dev receipts duplicates discover
ledger --env-file .env.dev receipts duplicates discover --apply
ledger --env-file .env.dev receipts duplicates confirm --left 101 --right 102 --expense 42 --reason 'Verified both original documents'
ledger --env-file .env.dev receipts duplicates confirm --left 101 --right 102 --expense 42 --reason 'Verified both original documents' --apply --expected-version VERSION_FROM_PREVIEW
ledger --env-file .env.dev receipts duplicates reject --left 101 --right 103 --reason 'Different purchases'
```

`discover` checks currently unlinked evidence. Without `--apply`, candidate
writes are rolled back; it never links documents or approves purchases.
`reject` also previews by default and requires the preview version to apply.
The authenticated **Duplicates** page offers the same preview/apply workflow.
Confirmation preserves both source documents, receipt fields, expense items and
categories. Reviewer, reason, original links and resulting links are retained in
a durable audit event. Confirmation does not approve OCR or category choices.

## Reconcile deleted or renamed source documents

Deleting an inbox PDF does not delete its saved purchase or extraction history.
To reconcile one source folder on isolated development, preview first:

```bash
ledger --env-file .env.dev receipts reconcile-sources --source-prefix electronic/2026-10-27/
ledger --env-file .env.dev receipts reconcile-sources --source-prefix electronic/2026-10-27/ --apply --expected-version VERSION_FROM_PREVIEW
```

The command locates moved files by SHA-256, archives records whose source is
missing or replaced, and records every change in the audit history. Purchases,
items, categories and OCR caches remain intact. The receipt list
hides archived source copies by default. Select **Show archived or deleted receipts** on the
receipt list to inspect retained history. Reconcile again after restoring an
original file to reactivate that source record. An unavailable source folder
aborts the operation; a changed folder or record requires a fresh preview.
Document and image-preview requests refuse files with a different SHA-256 from
the recorded evidence, preventing reuse of a filename from displaying a
replacement PDF against older receipt data. No OCR refresh is needed for source
location reconciliation.


### Printed departments and store contact fields

Receipt extraction retains optional store phone and printed tax registration
(RT) numbers separately from payment identifiers. Header phone extraction
excludes fax, customer, shipping and billing sections; conflicting readings
remain empty. Tax registration requires an observed full numeric RT account.
These optional fields do not add a review requirement when absent.

Printed department headings and original item coordinates determine department
membership, allowing OCR alignment variation. Dedented rows, summaries and new
pages end the scope; missing geometry does not imply membership. Fresh and
cached parsing share this rule, including rechecking older cached labels.
The displayed **Section** column represents the printed receipt grouping and stays
separate from accounting Category. Existing records and APIs retain the compatible
`department` field name. It is retained on extracted
items in evidence and expense JSON, projected conservatively onto matching
canonical items and displayed in receipt and expense details. This requires no
new database column. Item names/amounts changed by review are not assigned a
stale department from a different source item.

After updating this result-message shape, reload the collector before workers
and cached re-extraction. Existing messages without optional metadata remain
readable. Re-extraction does not require deleting the OCR cache.


### Categorization during receipt persistence

Fresh imports and cached re-extraction apply the same deterministic category
rules as item review, without product enrichment or model calls. Approved scoped
rules and existing categories take precedence. A printed Section can support an
existing high-confidence category rule when the item reading is unresolved;
unknown items/sections and inactive categories stay unresolved.

Refresh reuses canonical item IDs for exact name/amount matches, preserving
categories, descriptions, accepted matches and audit links, including repeated
identical rows. It adds new rows and removes only unmatched unreviewed rows.
If a manually categorized or described item cannot be matched, automatic
canonical replacement is skipped and `receipt_item_refresh_preserved` is logged;
fresh receipt evidence remains available for review. Audited allocation/date
protections still apply. Category persistence shares the receipt transaction and
is visible in the `receipt.categorization` trace span.


### Consolidating already-booked duplicate purchases

Use `ledger receipts duplicates merge --expense FIRST_ID --duplicate-expense SECOND_ID
--auto-select --reason 'Confirmed both documents represent the same purchase'`
with explicit `--env-file .env.dev`. Without `--apply`, this is read-only.
The IDs identify the pair; `--auto-select` chooses the canonical purchase in code.
The preview reports the selection policy, validation/confidence comparison,
chosen keeper, superseded expense, original rows and current version. Ranking
prefers receipt totals reconciled against printed tax, item reconciliation,
fewer explicit field conflicts and review reasons, core field coverage, complete
extraction, then stored coverage confidence. An inferred balancing tax cannot
make a conflicting printed tax pass. Item variance and unresolved review reasons
remain visible even when one source is selected. Ties retain the
oldest ID. Coverage confidence is not proof of correctness. This selection never
changes the extracted values or bypasses human duplicate confirmation.

Repeat the same command with `--apply --expected-version VERSION_FROM_PREVIEW`
after reviewing it. Apply requires the updated reporting views installed through
`ledger --env-file .env.dev database setup`. It relinks duplicate evidence to the
chosen purchase, records confirmed duplicate links, retains the old expense and
its items as superseded history, and excludes that expense from active analytics
and the duplicate source from the normal receipt list. Both original documents,
OCR observations and item decisions remain stored. An atomic audit retains the
before/after state and selection reason. Stale previews, rejected pairs and bank
links on the purchase being superseded require separate review. Same-merge
retries are idempotent. Receipt refresh preserves the merge markers and cannot
reactivate the superseded purchase.

Explicit DATE/TIME rows outrank unlabeled dates. Contest/promotion closing dates
are metadata. A timed full date corroborated by a separately printed short date
in the same pass can resolve a single-character date conflict when observed
clock readings agree. Larger date/time corruption can be resolved when that
full timed date also agrees with a full date from a different OCR engine on the
same page/run. Repeated passes do not count as independent engines. Multiple
equally supported dates and conflicting times on the selected date remain in
review. Original candidates and the selection reason are retained. These rules
apply across merchants/documents.


Confirmed superseded source copies show **Duplicate of [canonical expense]** in
receipt Status. Their original extraction warnings are available under
**Historical extraction**, rather than active review prompts. Item/allocation
review actions belong to the active purchase. Raw processing/extraction fields
remain unchanged in the API, alongside derived `receipt_status` and `duplicate_of`.
Canonical expense links skip superseded evidence when choosing a document.


### Discarding receipts in the app

Use **Delete receipt** on the receipt list or detail page to discard an unwanted
receipt. **Undo** restores it immediately; **Show archived or deleted receipts**
also provides a **Restore receipt** action later. No CLI command is required.

Deleted receipts leave the active list. A purchase leaves active accounting totals
when all its supporting receipts are deleted. Another retained receipt keeps a
shared purchase active. Original files, OCR results, item identities, categories
and audit history remain intact. Reprocessing preserves the deletion. Restoring
reactivates the retained purchase; a receipt deleted before extraction still needs
normal processing after restoration. The former duplicate-review page redirects
to the receipt list. Historical duplicate decisions remain available as evidence.


### Receipt progress dashboard scopes

The Receipt progress dashboard separates **Latest batch — persistence and
outcomes** from **All batches — inventory and retained errors**. Failed requests
and unknown outcomes describe the recorded latest batch. Retained dead-letter
messages include older batches and individual OCR passes; they are neither a
latest-batch failure count nor a count of failed receipts. The selected Grafana
time range does not restrict broker queue contents to a batch.

Update this dashboard alone using the configured monitoring credentials:

```sh
make monitoring-receipt-progress-check
make monitoring-receipt-progress-apply
```

The commands prompt for required credentials and preserve the current Grafana
folder and resource version. They change no queues or other dashboards.


### Printed item savings

Explicit **INSTANT SAVINGS** deductions apply once to their associated item,
including a discount amount on the immediately following amount-only row and
common OCR initial-letter confusion. Named products with wrapped price rows
retain their own adjustments. Weight/unit-price details are not extra purchases.
**YOU SAVED** rows describe savings already reflected in the price and are not
another deduction.

A missing discount amount, an unpriced intervening product or a discount larger
than its product amount remains `unresolved_item_adjustment` and requires review.
The parser does not borrow amounts from neighbouring purchases or other receipts.
A discount fix does not prove the remaining items reconcile to the subtotal.


### Item price evidence and reconciliation

Fresh OCR and cached re-extraction use the same ordered item-price selector.
It associates product descriptions across original passes independently of
price agreement, preserving repeated purchases and refusing ambiguous missing
rows. Split price columns use retained geometry when available; legacy passes
use only unique ordered row associations. Unpriced products can be recovered
from corroborated original observations between matching neighbouring products.

An amount can replace a selected price when different OCR engines agree within
the same run/page. Explicit currency and diverse render evidence can resolve a
spurious leading digit. A recognition-confidence fallback requires a score of
at least 90 and a margin of 15 over competing readings; these are heuristic
quality thresholds, not correctness probabilities. Strong conflicting readings
stay in review. Printed weight times unit price can corroborate an amount
already observed as a literal price, never invent a new price.

Across adjacent pages, at least two consecutive boundary products must match
(including a strong description anchor) and agree on observed gross prices
before overlap is collapsed. The later page retains its complete adjustment
rows; both pages remain linked in evidence. Repeated products within a page
remain separate. No expected subtotal or total is passed into price selection.
Item sums and subtotal/tax/total arithmetic validate its output afterward.

On the receipt's **Provenance** graph, item-amount decision nodes link to the
original OCR pass, line, candidate prices, confidence and retained geometry.
Unchanged base readings are distinguished from corroborated selections and
unresolved conflicts. Raw OCR/cache text remains unchanged. Paddle recognition
polygons are retained for future runs, following the [PaddleOCR output
format](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/quick_start.en.md).
Older caches cannot acquire missing coordinates without fresh OCR.

Reload the collector before publishing item-evidence results: its result-message
validator must understand the new provenance field. Reload workers to use the
same selector and retain recognition geometry for new OCR work.
