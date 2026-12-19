# SumaiBoard verification harness

The freeze-regression harness for this repository, stored in-repo so
the repository is the single source of truth for the verification
infrastructure as well as the product code. (Reconstructed
2026-12-20 after the previous UMIDORI-only harness was deleted by a
user-ordered cleanup; design:
`sumaiboard-harness-rebuild-design-20261220.md` in the G1-07 records.
The UMIDORI copy is a working clone only, never the original.)

## Layout

```
harness/
  README.md                     this file
  runner/
    run_freeze_regression.sh    serial runner (taskset 2 CPUs + nice)
    suites-core29.txt           core-29 suite list (baseline set)
    suites-all45.txt            all-45 suite list (execution order)
  stack/
    docker-compose.freeze.yml   app + mysql + anchorstore (main/fixa/fixd)
    docker-compose.g103test.yml app + mysql (g103test shape, fixed values)
    Dockerfile.faketime         product image + libfaketime layer
  anchor/
    anchor_store.py             append-only anchor store (sha256
                                aa391eb505e633b980d48015fb3ffa8c2cf
                                91543b4170915a10d026a58732732)
    setup_anchor_tokens.py      per-run token / vendor-key generation
  aggregate/
    summarize.py                dual-method aggregation (A = summary.tsv,
                                B = raw-log recount; A == B required)
  vendor-stub/
    make_package.py             signed vendor-notice package builder
                                (test_g106_b8.py module C)
```

## Operating rules

- **Repo first, machine second.** Harness changes are committed here
  first; UMIDORI only ever runs a clone of a pushed commit. Never
  edit the harness solely on UMIDORI.
- **One test stack at a time.** Suites run serially; each suite gets
  a freshly booted stack of its shape, torn down afterwards
  (`docker compose down -v` for the run's own scratch projects).
  Build a stack when needed, dismantle it when done; nothing stands
  permanently.
- **Secrets are generated, never stored.** Anchor tokens and the
  test vendor Ed25519 key are generated per run by
  `anchor/setup_anchor_tokens.py` into a runtime directory outside
  the repository (files mode 0o600). `anchor-tokens.txt` and
  `vendor-private.b64` must never be committed.
- **Delivery executor plugin**: the g104-generation stacks (freeze
  and fixd composes) mount `tests/live/g104_test_executor.py` into
  the app container read-only and set `G104_TEST_EXECUTOR_PLUGIN` to
  it, exactly as the plugin's own docstring prescribes; without it
  the delivery execute entry point is fail-closed (RW3-M02) and the
  FIX-O delivery checks cannot pass. The g103-generation stack does
  not use this mechanism.
- **fixd topology** (`stack/docker-compose.fixd.yml`): the fixd
  suite hardcodes the app on host port 19599 and a seed probe from
  inside the app container to MySQL at 127.0.0.1:15016, across
  `docker restart` of the app. MySQL therefore owns the network
  namespace (port 15016); app and anchorstore share it, and the
  published ports live on the mysql service.
- **DB grants**: after each stack boots, the runner grants the
  `PROCESS` privilege to the app DB user. The post-unknown resolution
  protocol reads `information_schema.innodb_trx` to establish its
  termination proof and stays fail-closed (proof_pending) without
  visibility of other sessions' transactions; the g106-b1 IM-E03
  checks exercise exactly that path.
- **Anchor topology**: `anchor_store.py` binds 127.0.0.1 only, so the
  anchorstore container shares the app container's network namespace
  (`network_mode: service:app`) and the app reaches it at
  `127.0.0.1:<STORE_PORT>`. The same container runs `store_relay.py`
  (all interfaces, STORE_PORT+100) forwarding to the store, and the
  app service publishes the relay port on the host loopback as
  STORE_PORT, so host-side consumers (suites, liveness proof) reach
  the same store.
- **Stack forms differ per shape** (PUBLIC_SAMPLE_MODE): the main
  and g103 shapes run the public sample form (true); the fixa shape
  runs the non-public demo form (false, its user-management
  operations are refused in public sample mode); the fixd shape runs
  the public form. Guest login exists only in the public sample form,
  so suites using it cannot run on the fixa shape.
- **Product vs harness separation** is by path: product diffs are
  compared with `harness/` excluded from the numstat scope. A
  harness-only change does not bump the product version.

## Running a freeze regression

```sh
git clone <repo> /root/build/<batch>/repo && cd /root/build/<batch>/repo
REPO_DIR=$PWD RUN_DIR=/root/build/<batch>/run \
EVIDENCE_DIR=/root/build/<batch>/evidence \
  bash harness/runner/run_freeze_regression.sh
python3 harness/aggregate/summarize.py /root/build/<batch>/evidence
```

Environment knobs: `SUITES_FILE`, `ONLY` (comma-separated suite ids
for probes), `FAKETIME` (default `2026-11-30 12:00:00`), `APP_CPUS`
(default 0.5), `SUITE_TIMEOUT` (default 1800s).

The runner records, per anchor-using run, the anchor-store liveness
proof (store.py sha256 + PUT/GET round trip, `ANCHOR-LIVE`) in the
driver log before any suite starts; a run without a proof is not
started. Evidence (raw logs + summary.tsv) is kept next to
summary.tsv, per the long-standing evidence rule.

## Suite-side fixture paths (deployed by the runner from this repo)

- `test_g103_schema.py` reads DB passwords from
  `/root/build/g103/docker-compose.g103test.yml` -- the runner copies
  `stack/docker-compose.g103test.yml` there.
- `test_g106_b8.py` reads `docs/manual` at
  `/root/build/g106-b8/mod-c/repo` (runner symlinks the clone) and
  the vendor stub at `/root/build/g106-b8/vendor-stub/make_package.py`
  (runner copies `vendor-stub/make_package.py` there; the signing key
  comes from `VENDOR_STUB_KEY_FILE`).
- `test_g106_b8.py` module D takes the running stack's anchor tokens
  via `G106_B8_TOKENS_FILE` and the app container via
  `G104_APP_CONTAINER` (both set by the runner).
