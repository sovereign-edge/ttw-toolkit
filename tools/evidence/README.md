# evidence (`ttw-evidence`)

Provenance for everything the toolkit captures: a WARC record for every capture, a
daily manifest of file hashes, a trusted timestamp on each manifest, verification of
all of it, and export bundles a third party can check without the toolkit.

The question it answers: "can you show that this file existed, unchanged, at that
time?" The chain is: an RFC 3161 timestamp proves the manifest existed at a moment,
the manifest lists the raw file's SHA-256, the raw file still hashes to that, and the
WARC record carries the same hash as its payload digest.

## Install

From the repo root:

```bash
uv sync --all-packages
uv run ttw-evidence --help
```

Optional: the OpenTimestamps client (`pip install opentimestamps-client`, command
`ots`). When it is on `PATH`, `timestamp` also stamps each manifest with it.

No credentials are needed. The only network calls are to the timestamp authority
(default `https://freetsa.org/tsr`, override with `TTW_TSA_URL`; its certificates are
fetched once from freetsa.org and cached under `data/manifests/tsa/`, override the
signer certificate URL with `TTW_TSA_CERT_URL`), and to the OpenTimestamps calendars
if `ots` is used.

## Usage

```
ttw-evidence warc sync                       write a WARC record for every capture that has none
ttw-evidence warc verify [--since 7d]        re-read every referenced WARC record, compare to captures.sha256
ttw-evidence manifest [--date YYYY-MM-DD]    write data/manifests/<date>.sha256 for the day's files
ttw-evidence timestamp [--date] [--tsa-url] [--no-ots]   trusted timestamp for the manifest's SHA-256
ttw-evidence verify [--date]                 recompute every manifest hash; verify the RFC 3161 token
ttw-evidence export --out bundle.zip (--url <tracked url|id> | --tool <tool> [--since 7d] | --capture <id>... | --story <slug>)
ttw-evidence manifests                       list manifests
ttw-evidence timestamps                      list timestamps
```

Dates are UTC days. `--date` defaults to today (UTC).

### WARC records

Since this build, every `insert_capture` in `ttw_core.store` appends a record to
`data/warc/<tool>/<yyyy-mm-dd>.warc.gz` (date of capture, UTC) and stores the file path
and record id in `captures.warc_path` and `captures.warc_record_id`. Nothing changes
for the tools; the shared store does it. If the WARC write fails the capture is still
stored, the columns stay NULL and the error lands in `note` (`; warc: ...`).
`warc sync` backfills older captures and is idempotent.

What a record from this tool is and is not:

- A `response` record for captures with an HTTP status: an HTTP status line and the
  stored response headers, then the body. `content-encoding` and `transfer-encoding`
  are dropped and `content-length` is set to the stored length, because the toolkit
  stores the body after transport decoding (gzip, chunking), not the wire bytes. Every
  record says so in a header: `WARC-X-TTW-Note: body stored decoded`. A replay tool
  will serve the page correctly; a forensic reading of transfer encodings is not
  possible, the toolkit never had those bytes.
- A `resource` record for captures without a status (manual imports, fixtures), with
  `WARC-Target-URI` set to the URL the copy was declared to come from.
- `WARC-Payload-Digest` is `sha256:<hex>`, the same value as `captures.sha256`, so a
  record can be checked against the database, a manifest or a raw file directly.
- `WARC-Date` is the capture time. The original request URL, when it differs from the
  final URL, is kept in `WARC-X-TTW-Requested-URI`.
- Each file opens with a `warcinfo` record naming the software. Each record is its
  own gzip member, so files are appended to safely (with a file lock) and can be read
  with warcio, `warcio index`, pywb, or any WARC reader.

### Daily manifests

`manifest` writes `data/manifests/<date>.sha256` listing every raw file, text file
and WARC file whose capture date is that day, in `sha256sum` format
(`<hex>  <path relative to the data directory>`), sorted, after one comment line with
the tool version, generation time and file count:

```
# ttw-toolkit 0.1.0 evidence manifest for 2026-09-24; generated 2026-09-24T08:03:18Z; 1186 files; paths relative to the data directory
000011fcc0b0...  raw/archiver/2026/09/24/000011fcc0b0....html
```

It is idempotent: regenerating an unchanged day leaves the file byte-identical (it is
not rewritten, so the generation time stands). If the day's files changed since the
last manifest (a later capture the same day, a WARC backfill), a new manifest is
written and the old one is kept, renamed `<date>.sha256.superseded-<time>`, along with
its tokens; the old row in `evidence_manifests` is marked `superseded`. Nothing is
overwritten silently. Files a row references that are missing on disk are reported and
not listed.

`sha256sum -c` does not know comment lines; from the data directory:

```bash
cd data && grep -v '^#' manifests/2026-09-24.sha256 | sha256sum -c --quiet
```

### Trusted timestamps

`timestamp` hashes the manifest file, builds an RFC 3161 request (SHA-256, random
nonce, certificate requested), POSTs it through `ttw_core.fetch` (rate limited,
recorded, no retries) and stores the request as `<manifest>.tsq` and the full response
as `<manifest>.tsr`. The token is verified at once: message imprint, nonce, signature
against the cached TSA signer certificate (or, failing that, the certificate embedded
in the token, which is noted). A row goes into `evidence_timestamps` either way;
failures (network, HTTP error, TSA rejection, verification) are recorded with the
error and never retried automatically. Run `timestamp` again later; a manifest that
already has a verified token is not stamped again.

Signature verification handles RSA and EC keys. `rfc3161ng` is used for the ASN.1
work only: its own `check_timestamp` fails on EC-signed tokens, and freetsa signs with
an EC key as of this build.

If `ots` is installed, the manifest is also stamped with OpenTimestamps
(`<manifest>.ots`). That proof is pending until a Bitcoin block confirms it;
`ots upgrade <manifest>.ots` later completes it and `ots verify` checks it.

### Verify

`verify` prints one line per check, `ok`, `mismatch` or `missing`: every file in the
day's manifest against the disk, the manifest file itself against its recorded hash,
and every timestamp token against the manifest hash. Exit status 1 if anything is not
ok. A token stored earlier as unverified that checks out now (for example after the EC
fix) has its row marked verified.

### Export bundles

`export` writes a zip for a set of captures selected by tracked URL (archiver id or
URL), by tool and age, by capture ids, or by story slug (`--story` needs the
`stories` and `story_links` tables from ttw-story; without them the command says
so). The bundle holds, in deterministic order with fixed timestamps:

- `raw/...` and `text/...`: the files under their original relative paths
- `bundle.warc.gz`: the selected captures' WARC records copied from the daily files
- `captures.csv`: the database rows
- `manifests/<date>.sha256` with `.tsq`, `.tsr` and `.ots` for each capture day that
  has a manifest, and `manifests/tsa/` with the TSA certificates
- `manifest.sha256`: hashes of every file in the bundle
- `README.md`: what is inside and how to verify it

Two exports of the same selection at the same `now` are byte-identical.

## Worked example

```bash
uv run ttw-evidence warc sync                       # scanned 682, written 682
uv run ttw-evidence warc verify | tail -1           # 682 records checked, 0 not ok
uv run ttw-evidence manifest --date 2026-09-24      # written: manifests/2026-09-24.sha256 (1186 files ...)
uv run ttw-evidence timestamp --date 2026-09-24     # rfc3161: verified 2026-09-24T08:03:20Z token manifests/2026-09-24.sha256.tsr
uv run ttw-evidence verify --date 2026-09-24        # 1188 checks, 0 not ok
uv run ttw-evidence export --url 3 --out data/exports/2026-09-24_cnn-ai-ship.zip
```

The recorded run is in `data/reports/evidence/2026-09-24_recorded-run.md`.

## Verifying a bundle without the toolkit

```bash
unzip 2026-09-24_cnn-ai-ship.zip -d bundle && cd bundle
sha256sum -c manifest.sha256                                  # every file in the bundle
grep -v '^#' manifests/2026-09-24.sha256 | sha256sum -c --ignore-missing   # bundle files against the day's manifest
openssl ts -verify -in manifests/2026-09-24.sha256.tsr -data manifests/2026-09-24.sha256 \
  -CAfile manifests/tsa/cacert.pem -untrusted manifests/tsa/tsa.crt        # Verification: OK
openssl ts -reply -in manifests/2026-09-24.sha256.tsr -text | grep 'Time stamp'
warcio index bundle.warc.gz                                   # record list with digests
ots verify manifests/2026-09-24.sha256.ots                    # if an .ots is present
```

`openssl ts -verify` validates the whole certificate chain and the signature, which is
the independent check; the toolkit's own `verify` checks imprint, nonce and signature
against the cached signer certificate.

## Python API

```python
from ttw_evidence.core import Evidence

ev = Evidence()  # Evidence(conn=None, data_dir=None, now=None, fetcher=None)
ev.warc_sync()  # WarcSyncResult(scanned, written, skipped_missing, failed, errors)
ev.warc_verify(since="7d")  # list[WarcCheck(capture_id, warc_path, record_id, result, detail)]
ev.manifest(
    "2026-09-24"
)  # ManifestResult(id, date, path, sha256, lines, changed, superseded_path, missing)
ev.timestamp(
    "2026-09-24"
)  # list[TimestampResult(id, manifest_id, method, tsa_url, token_path, timestamp_utc, verified, error, notes)]
ev.verify("2026-09-24")  # list[VerifyLine(kind, path, result, detail)]
ev.export("out.zip", url=3)  # ExportResult(path, capture_ids, files, manifest_dates, sha256)
ev.manifests()
ev.timestamps()  # sqlite3.Row lists
ev.select_captures(url=..., tool=..., since=..., capture_ids=..., story=...)
```

## Tests

```bash
uv run pytest tools/evidence
```

Offline. The RFC 3161 path is tested against a token signed by a throwaway TSA
(`tests/fixtures/tsa/`, regenerated with `make_fixture.py` and the openssl CLI); the
TSA and certificate URLs are served from an in-memory transport. The live freetsa
exchange is covered by the recorded run.

## Limits

- Bodies in WARC records are decoded (see above). This is a property of the store,
  not of this tool.
- One TSA. Add a second `TTW_TSA_URL` run for belt and braces if a case needs it.
- `data/warc`, `data/manifests` and `data/exports` are evidence and stay on the
  operator's machine like `data/raw`; add them to `.gitignore` alongside it.
