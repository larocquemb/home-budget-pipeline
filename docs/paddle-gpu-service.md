# Shared Arsene GPU OCR

The native Mac development worker and both production workers can call the same
private GPU PaddleOCR service on Arsene, like their existing remote Ollama calls.
Only rendered page images and OCR observations cross this interface. The service
has no database, RabbitMQ credentials, source receipt mount or financial-write API.
It uses Paddle GPU 3.4.0/CUDA 12.9, PaddleOCR/PaddleX 3.8.0 and the tested
PP-OCRv6 medium detector/recognizer. One process and one inference thread own the
model. Ollama and Paddle share the physical GPU; simultaneous workloads can change
latency and available memory.

## Shared results versus Ledger caches

The service writes shared results to PVE-backed storage, mounted into Podman at
`/ocr-results`. The Arsene host path is
`/mnt/brownrook/home-budget/receipts/derived/paddle-gpu-results`; the same directory
is visible through the existing Kubernetes PVC at
`/data/receipts/derived/paddle-gpu-results`, and on the PVE SMB share at
`//pve/files/brownrook/home-budget/receipts/derived/paddle-gpu-results`.
The GPU model weights remain in Arsene's local `paddle-gpu-service-models` volume.
Results are keyed
by the request image bytes, actual model file hashes, package versions, fixed OCR
settings and implementation hash. Both environments reuse a matching result.
Model/configuration/code changes produce a different cache key. Clients cannot
overwrite cached results, and failed inference is never cached. Corrupt entries
are retained with a `.corrupt` suffix before recomputation. Images are not retained;
the cached OCR text is private receipt data and belongs in the private backup policy.
Only the GPU service writes this directory. Read-only inspection and backup can
use PVE or the existing PVC; dev and production clients continue using HTTP.
Central storage does not itself confirm that a backup job includes the cache.

Ledger's existing dev and production OCR caches remain separate. Those caches
include the complete rendering/Tesseract/Paddle/selection pipeline and extraction
artifacts, and currently use source filenames as keys. Sharing that writable
directory would allow a development run to replace production observations even
when both use the same Paddle service. The shared service cache avoids repeated
GPU work without coupling those histories or the databases.

## User-run rollout

The following are prepared commands, not evidence of deployment. Use the existing
Mac `.venv`. No new virtual environment or Mac Paddle source build is needed for
remote inference. Activation checks run synthetic OCR through the HTTP client.

On the Mac, from the repository root:

```bash
make ocr-gpu-prepare
rsync -avR --exclude __pycache__ --exclude '*.egg-info' \
  Dockerfile.paddle-gpu pyproject.toml README.md Makefile src \
  scripts/paddle_gpu_service.sh arsene:home-budget-paddle-gpu/
scp .validation/paddle-service/service.env \
  arsene:home-budget-paddle-gpu/.env.paddle-gpu
```

`prepare` creates a private random bearer token and fails if the file already
exists, preserving existing credentials. Reuse it on subsequent starts. The env
file is private; do not paste it into chat, Jira or source control.

On Arsene:

```bash
cd ~/home-budget-paddle-gpu
chmod 600 .env.paddle-gpu
make ocr-gpu-build
make ocr-gpu-up
make ocr-gpu-logs
```

The service binds only Arsene's private LAN address, `192.168.2.201:11436`.
NVIDIA CDI mounts the driver and GPU. The local model volume and PVE result
directory persist across container replacement. `up` verifies that the cache
parent is on a mounted CIFS/NFS filesystem and refuses a local fallback if it is
missing. Arsene's existing `/mnt/brownrook` SMB mount is managed by its persistent
systemd mount/automount configuration. An alternate already-mounted network
directory can be selected with `PADDLE_RESULT_CACHE_DIR=/absolute/path` in the
operator's environment. No new SMB credentials are added to the container.
Startup requires CUDA, verifies a GPU tensor, recognizes
synthetic text and hashes the downloaded model files before becoming ready.
This build installs the prebuilt GPU wheel; it does not compile Paddle.

For an existing local result volume, stop the service before copying its cache
entries into the PVE directory. Retain the previous container and named volume
for rollback, recreate the service using `make ocr-gpu-up`, and verify atomic
replace/read-back plus a synthetic miss followed by a cache hit. Model hashes,
package versions and implementation fingerprint should remain unchanged. Remove
synthetic probe results before a cold receipt benchmark. Moving the storage
does not require rebuilding the GPU image or changing Ledger databases.

On the Mac, after startup completes:

```bash
make ocr-gpu-check
make ocr-gpu-dev
```

The second command preserves a private `.env.dev` snapshot before setting
`HOME_BUDGET_PADDLE_URL`, `HOME_BUDGET_PADDLE_TOKEN`,
`HOME_BUDGET_PADDLE_TIMEOUT=120` and `HOME_BUDGET_PADDLE_OCR=true`.
Restart the native dev receipt worker using its existing Ledger service workflow
so it reloads `.env.dev`:

```bash
ledger --env-file .env.dev receipts services reload
```

Process representative real receipts in dev and compare
retained text, geometry, totals, product codes and missing-field rates before
production activation. Existing cache hits do not run fresh OCR; use the existing
audited OCR refresh workflow for that validation, preserving baseline artifacts.
No cache rebuild or queue publication is performed by these infrastructure targets.

After merging/deploying the new application image and worker manifests through
the existing release workflow, activate production from the Mac:

```bash
make ocr-gpu-prod
```

This verifies remote synthetic recognition, writes the URL/token to a Kubernetes
Secret named `paddle-remote` and requests Argo CD restarts of its Deployment clients.
It uses `.env.k3s` for cluster selection. It refuses activation if the deployed
manifests do not reference that Secret. Inspect rollout and real-receipt telemetry
afterward. Until the Secret exists, the optional reference preserves local CPU OCR.
Both workers record the remote GPU/model metadata and shared-cache hit status in
each Paddle pass. A remote timeout/failure is recorded as a failed Paddle pass;
the existing Tesseract candidates remain available for selection.

## Operations and rollback

### Production worker capacity and receipt timing

For the storage link investigation, import
`ops/monitoring/dashboards/network-capacity.json` into Grafana's Infrastructure
folder. It defaults to PVE and shows interface throughput, receive/transmit
utilization against exporter-reported link capacity, reported speed, and packet
errors/drops. Receive and transmit utilization are separate because the link is
full duplex. It excludes common virtual/overlay interface names and shows only
hosts with existing node-network metrics; missing Arsene collection is not
represented as zero. A VM's reported link speed may exceed its hypervisor's
physical uplink, so use the PVE host when assessing the storage-server bottleneck.
Compare utilization during the rebuild with cache and OCR stage timings before
deciding whether a faster network interface would improve receipt throughput.

Arsene was observed with 16 physical CPU cores, 32 hardware threads, 91 GiB of
RAM and about 74 GiB available during rollout preparation. The production scaler
allows up to six Arsene workers, each requesting two CPUs and 8 GiB with a
four-CPU limit. Longbow retains one fixed worker. Native OCR thread limits keep
these workers from multiplying into unrestricted CPU pools. KEDA controls actual
replicas from queue demand; this is a ceiling, not six permanently busy workers.

Grafana retains receipts/minute. The OCR Performance dashboard adds receipt-weighted
mean processing time, separate Ledger cache-hit time, Tesseract's share of fresh
receipt time and an exclusive phase breakdown. Phase values sum to each worker's
measured receipt-processing duration. The breakdown separates image preparation,
Paddle HTTP requests, Tesseract recognition, Tesseract layout OCR, layout assembly,
OCR validation/consensus, field extraction/checks, document work and coordination.
Queue waiting and the collector's later database commit are outside that duration.
GPU HTTP time includes client/network/server waiting; it is not CUDA kernel time.

Phase timing is logged as `event=receipt_processing_timing`. Historical cache OCR
cost is not attributed to a new cache-hit request. The dashboard's phase means
use summed seconds divided by counted receipt events across workers, not an
unweighted mean of worker averages. New phase panels remain empty until newly
instrumented workers report; older OCR metrics remain accessible with policy All.

To update only the existing progress, receipt telemetry and OCR dashboards:

```bash
make monitoring-receipt-performance-check
make monitoring-receipt-performance-apply
```

The existing `.env.monitoring` wrapper supplies the monitoring host, trusted CA
and authentication workflow. It may prompt for the Grafana admin password and
configured SSH/become credentials. Apply preserves dashboard IDs/folders and
saves original resources under private `.validation/grafana-updates/` before PUT;
resource versions protect concurrent dashboard edits. Other dashboards, queues
and application services are outside this target.

Deploy the application image/manifests before `make ocr-gpu-prod`. Both production
worker hosts were able to reach the existing Arsene GPU service's authenticated
health endpoint during preparation. This verifies connectivity, not deployment
of the new application or a completed production OCR run. The GPU service image
does not need rebuilding for application policy/timing changes.

For a production full-cache run, first retain the existing cache evidence, then
use the existing cluster context and run the application command inside a worker:

```bash
kubectl --context brownrook-k3s1 -n home-budget exec deployment/receipt-worker-arsene -- \
  ledger ocr-cache rebuild --verbose
```

This queues a new cache-only batch; publication is not completion. Inspect worker
throughput, distinct batch results saved, failed/unknown outcomes and phase timing
afterward. Financial corrections are preserved by the existing cache-only workflow.

### GPU-first receipt processing

With a remote Paddle URL configured, the application defaults to
`HOME_BUDGET_OCR_POLICY=paddle-first`. `exhaustive` retains the original complete
Tesseract search for baseline comparison or difficult receipts. Without a remote
URL, the default remains `exhaustive`.

The adaptive search starts with raw Paddle at 200 DPI. A successful reading that
passes confidence, date, header arithmetic and item-allocation checks can stop
there. Confidence checks require an average of at least 97%, and uncertain
numeric lines below 95% or other lines below 90% need exact independent agreement.
Otherwise a second GPU reading at 300 DPI is attempted when the first GPU
request was readable, followed by targeted Tesseract recovery at 200/raw/PSM6,
300/enhanced/PSM6 and 450/raw/PSM6 as needed. It performs at most two GPU and three
Tesseract recognition passes per page. An outage skips the second GPU call and
uses CPU recovery. Disabling Paddle explicitly preserves the full CPU search.

These checks are conservative heuristics, not a guarantee of OCR correctness.
Unresolved numeric disagreements and confidence concerns require receipt review;
they are retained rather than suppressed to make the fast path appear successful.
Page-level missing dates/totals also remain in the observations; the existing
receipt-level checks assess those fields over the complete receipt. There are no
receipt-specific overrides.

If a selected, accepted Paddle result supplies geometry for every selected line,
Ledger reuses those boxes and their recorded deskew transform. Otherwise it runs
the layout OCR fallback. Native PDF text or supplementary embedded lines without
matching Paddle geometry retain that fallback. Original scans are unchanged.

Each cache records `metadata.search_policy`. Pass metrics carry policy, search
pass count and initial/remaining fallback reasons. Loki receives
`event=ocr_search_decision` with elapsed page-search seconds, plus individual pass
durations, remote device and shared-cache hit status. The OCR pass metrics have a
bounded `search_policy` label, allowing Grafana to separate baseline and adaptive
runs. Compare whole-receipt duration and extracted-field quality as well as GPU
pass time; a shared-cache hit is not a fresh inference measurement.

Reload application workers after installing this change. The GPU service does
not need rebuilding: this policy runs in the receipt workers. Existing completed
caches remain baseline evidence until explicitly rebuilt; cache reuse does not
retroactively apply the new policy. Preserve them before rebuilding. The running
baseline was deliberately left unchanged while this optimization was prepared.

Use `make ocr-gpu-status` and `make ocr-gpu-logs` on Arsene. The container has
`unless-stopped` restart policy. Reboot startup also requires the host's rootless
Podman restart/user-lingering setup; verify that separately before relying on it.
The GPU endpoint is private HTTP, as with existing private Ollama calls; do not
expose this port to the internet. Protect both private volumes and the token.

To replace the service, use `make ocr-gpu-down`, rebuild and start it again; named
volumes are retained. To roll back dev, restore its private pre-GPU env snapshot
and restart the worker. To roll back production, remove `HOME_BUDGET_PADDLE_URL`
from the `paddle-remote` Secret through the infrastructure workflow and restart
its clients through Argo CD. With no remote URL, the application uses its local
CPU Paddle path. Preserve source/cache evidence before any rebuild or deletion.

The synthetic benchmark demonstrated identical readings and approximately 87–96x
GPU speedup over a two-thread, oneDNN-disabled CPU control. It did not establish
production speedup, real receipt accuracy, or resolution of the separate CPU PIR bug.

## Paddle container CPU and host RAM

The `paddle-gpu-metrics` deployment on Arsene reads the rootless Podman
container's cgroup CPU time, memory current/working set and process/thread count.
It uses the existing authenticated OTLP client pipeline, has no Kubernetes API
token, mounts cgroups read-only, and mounts only a non-secret identity directory
from the receipt volume. It does not read receipt content or change inference.

`make ocr-gpu-publish-status` on Arsene publishes the running container identity
without restarting it. `ocr-gpu-up` publishes this metadata automatically for
new containers. CPU/RAM observations stop being available while the container
cgroup is absent. Refresh the identity after replacing the GPU container; simple
stop/start retains the container identity.

Import `ops/monitoring/dashboards/receipt-worker-capacity.json` for Paddle CPU
(percent of one logical core), host-RAM working set, process/thread count,
GPU utilization and RTX 3090 VRAM. A CPU reading of 100% means one logical core;
container host RAM is not CUDA VRAM, and the task count is not OCR parallelism.
The new CPU/RAM time series begins when the observer is deployed and is not
backfilled for previous benchmarks.
