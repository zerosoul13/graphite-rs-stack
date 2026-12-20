# GitOps image build/push and digest propagation (BRO-195)

This document describes how every Graphite stack service image is built,
pushed to public GHCR under `zerosoul13`, and recorded as an immutable digest in
the opt-in Talos + ArgoCD GitOps values file on `main`.

The Podman/Docker Compose deployment stays the default and is unchanged: all
`localhost/brownfield/*:local` tags and the pinned `docker/*.Dockerfile` build
paths remain as they are. ClickHouse stays pinned to upstream
`docker.io/clickhouse/clickhouse-server:26.3.78.119` and is not republished.

## Images and owners

| Service key | Source repository | Published image | Trigger |
| --- | --- | --- | --- |
| `ingest` | `zerosoul13/go-carbon-rs` | `ghcr.io/zerosoul13/go-carbon-rs` | push to `main`, `workflow_dispatch`; tag releases via `release.yml` |
| `carbon-relay` | `zerosoul13/carbon-relay-rs` | `ghcr.io/zerosoul13/carbon-relay-rs` | push to `main`, `workflow_dispatch`; tag releases via `release.yml` |
| `graphite-api` | `zerosoul13/graphite-api-rs` | `ghcr.io/zerosoul13/graphite-api-rs` | push to `main`, `workflow_dispatch`; tag releases via `release.yml` |
| `graphite-web` | `zerosoul13/graphite-rs-stack` | `ghcr.io/zerosoul13/graphite-web` | relevant push to `main`, `v*` tag, `workflow_dispatch` |
| `graphite-web-exporter` | `zerosoul13/graphite-rs-stack` | `ghcr.io/zerosoul13/graphite-web-exporter` | relevant push to `main`, `v*` tag, `workflow_dispatch` |
| `grafana` | `zerosoul13/graphite-rs-stack` | `ghcr.io/zerosoul13/grafana` | relevant push to `main`, `v*` tag, `workflow_dispatch` |

## GitOps values file

`deploy/k8s/overlays/local/images.env` on `zerosoul13/graphite-rs-stack` `main`
is the single digest ledger read by the local ArgoCD overlay
(`deploy/k8s/overlays/local`, Application `graphite-stack`):

```text
INGEST_IMAGE=ghcr.io/zerosoul13/go-carbon-rs@sha256:<digest>
CARBON_RELAY_IMAGE=ghcr.io/zerosoul13/carbon-relay-rs@sha256:<digest>
GRAPHITE_API_IMAGE=ghcr.io/zerosoul13/graphite-api-rs@sha256:<digest>
GRAPHITE_WEB_IMAGE=ghcr.io/zerosoul13/graphite-web@sha256:<digest>
GRAPHITE_WEB_EXPORTER_IMAGE=ghcr.io/zerosoul13/graphite-web-exporter@sha256:<digest>
GRAFANA_IMAGE=ghcr.io/zerosoul13/grafana@sha256:<digest>
```

`scripts/gitops_images.py` is the only writer. On every digest update it writes
the `.env` ledger. The G4 overlay consumes it through a `gitops-images`
ConfigMap (`envs: [images.env]`) plus Kustomize replacements into each
Deployment's container image. If a kustomize overlay instead pins images with
an `images:` block, the same script updates those entries (`name` stays the
Compose image name, `newName` is `ghcr.io/zerosoul13/<image>`, `newTag` is
replaced with `digest: sha256:...`); it leaves overlays without an `images:`
block untouched.

## Pipeline behavior

- **Stack-owned images** (`.github/workflows/publish-images.yml` in
  `graphite-rs-stack`): on a relevant push to `main`, a `v*` tag, or manual
  dispatch, builds `graphite-web`, `graphite-web-exporter`, and the custom
  Grafana image, pushes `:<tag-or-main>` plus an immutable `:sha-<commit>` tag,
  and commits the resulting digests to `images.env` plus the kustomize
  `images:` block in `kustomization.yaml` on `main`. The digest commit carries
  `[skip ci]` and only touches those two values files.
- **Component images**: each component repository's `.github/workflows/publish-image.yml`
  calls the pinned reusable workflow
  `.github/workflows/publish-component-image.yml@<stack-sha>` on every push to
  `main`. It builds the repository's root `Dockerfile`, pushes `:main` and
  `:sha-<commit>`, and commits its service digest to `images.env` on
  `graphite-rs-stack` `main` through a write-enabled deploy key stored as the
  `GITOPS_DEPLOY_KEY` Actions secret in the component repository.
- **Tag releases**: the existing `release.yml` / `component-release.yml` gate
  still owns release tags and pushes `ghcr.io/zerosoul13/<component>:<tag>`.
  After a successful `release` workflow run, each component repository's
  `.github/workflows/gitops-digest-on-release.yml` calls the pinned reusable
  workflow `.github/workflows/propagate-component-digest.yml@<stack-sha>`,
  reads the published tag digest, and commits it to `images.env` on `main`.
- Concurrent digest commits (for example two component repositories merging at
  the same time) retry fetch/reset/re-apply/push up to five times so updates to
  different lines do not race.

## Required repository configuration

- `GITOPS_DEPLOY_KEY` (Actions secret) in `carbon-relay-rs`, `go-carbon-rs`,
  and `graphite-api-rs`: the private key of a deploy key with write access to
  `zerosoul13/graphite-rs-stack`. The matching public key is registered on
  `graphite-rs-stack` with write access. Never commit or print the key.
- `graphite-rs-stack` main must remain writable by `github-actions[bot]` (the
  stack workflow uses `GITHUB_TOKEN` with `contents: write`) and by the deploy
  key (component workflows push the digest commit). If branch protection is
  added later, allow these writers or switch propagation to a pull request.
- GHCR packages must be public. Package visibility is checked after the first
  publish with an anonymous token request (see below).

## Verifying the loop

```bash
# 1. Confirm the workflow files and values ledger on stack main
gh api repos/zerosoul13/graphite-rs-stack/contents/deploy/k8s/overlays/local/images.env \
  --jq '.content' | base64 -d

# 2. Trigger a fresh stack publish without waiting for a merge
gh workflow run publish-images.yml --repo zerosoul13/graphite-rs-stack --ref main

# 3. Watch the run and read the reported digest
gh run list --repo zerosoul13/graphite-rs-stack --workflow publish-images.yml --limit 5
gh run view <run-id> --repo zerosoul13/graphite-rs-stack --log

# 4. Confirm the digest landed on main (and matches the published image)
git -C graphite-rs-stack fetch origin main
git -C graphite-rs-stack show origin/main:deploy/k8s/overlays/local/images.env

# 5. Confirm the GHCR package is publicly pullable (anonymous token)
token=$(curl -fsS "https://ghcr.io/token?scope=repository:zerosoul13/graphite-web:pull" | jq -r .token)
curl -fsS -H "Authorization: Bearer $token" \
  -H "Accept: application/vnd.oci.image.index.v1+json" \
  "https://ghcr.io/v2/zerosoul13/graphite-web/manifests/sha-<commit>"
```

## Honest scope boundary

- This workstream changes only image publishing, digest propagation, and the
  opt-in GitOps values ledger. It does not change the default Compose stack,
  drop-in/proof-capability statuses, or the Lean proof wall.
- ArgoCD's ability to sync the digest into a running cluster is verified by
  BRO-194/BRO-198 on the host with Talos/kubectl; this pipeline proves the
  build/push/digest-commit half on GitHub Actions.
