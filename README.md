# docker-ci

Docker images for CI pipelines, built and published by GitHub Actions for `linux/amd64` and
`linux/arm64`.

| Image | Contents |
|---|---|
| [`webo3/php`](https://hub.docker.com/r/webo3/php) | PHP, extensions and Composer, optionally with Node.js ([details](README.php.md)) |
| [`webo3/debian-base`](https://hub.docker.com/r/webo3/debian-base) | Debian with common CI tools ([details](README.debian-base.md)) |
| [`webo3/alpine-base`](https://hub.docker.com/r/webo3/alpine-base) | Alpine with common CI tools ([details](README.alpine-base.md)) |
| [`webo3/rsync`](https://hub.docker.com/r/webo3/rsync) | rsync and ssh on Alpine |

## How it works

- [`build-matrix.yaml`](build-matrix.yaml) lists every image: its tags, its parent and the exact
  upstream image it is built from (`php:8.4.28-fpm-alpine3.24`).
- Images are built in three tiers: OS base → PHP → PHP + Node.js.
- Every image is tested before it is published. Tags only move once both platforms pass.
- **Pull request:** the changed images, and the images built on them, are built and tested.
  A PR that changes `.github/workflows/` or `ci/` also builds the `canary` images listed in
  `build-matrix.yaml`.
- **Merge to `main`:** the same images are published to Docker Hub.
- **Every Monday:** all maintained images are rebuilt to pick up OS security fixes.
- **Renovate** opens PRs for PHP, Node.js and OS patch releases (one PR per PHP or Node.js
  version), and for GitHub Actions updates. They merge themselves once CI passes.

| Path | Role |
|---|---|
| `build-matrix.yaml` | What to build |
| `Dockerfile.*`, `rsync/` | How each image is built |
| `ci/` | Matrix tooling and the smoke test |
| `.github/workflows/` | CI |
| `renovate.json` | Version updates |

## How to

### Add a PHP or Node.js version

New release lines (PHP 8.6, Node.js 28, Alpine 3.25, Debian 13) are listed on Renovate's
*Dependency Dashboard* issue but get no PR. Don't approve them there: that would replace an
existing version. Add entries to `build-matrix.yaml` instead:

```yaml
php_images:
  - base: alpine-base:3.24
    php: php:8.6.0-fpm-alpine3.24     # exact upstream tag
    tags: [8.6-alpine]

php_node_images:
  - base: 8.6-alpine                  # first tag of the parent entry
    node: node:24.23.0-alpine3.24
    tags: [8.6-node24-alpine]
```

Run `python3 ci/matrix.py validate`, then open a PR. CI builds and tests the new images.
To move `latest`, move the tag to the new entry.

### Retire a version

Add `frozen: true` on the line right after the pin. Images built on it must be frozen too.

```yaml
  - base: alpine-base:3.20
    php: php:8.1.32-fpm-alpine3.20
    frozen: true
    tags: [8.1-alpine]
```

Frozen images stay on Docker Hub but are no longer rebuilt or updated by Renovate.

### Fix a PR that says "Upstream images not ready"

Docker Hub publishes each architecture of an image separately; arm64 often comes hours after
amd64. CI checks this before building, and the PR fails at once with the missing image and
architecture. Once it is published, click *Re-run failed jobs* on the run, or tick the PR's
checkbox on Renovate's *Dependency Dashboard*.

### Rebuild an image by hand

*Actions → build → Run workflow*:

- `images`: comma-separated tags (`8.4-alpine, 8.4-node24`) or `all`
- `include_frozen`: needed to rebuild a frozen image
- `with_children`: also rebuild the images built on it

### Build and test locally

Requires Docker with buildx, Python 3, and PyYAML or [yq](https://github.com/mikefarah/yq).

```bash
python3 ci/matrix.py validate                                 # check build-matrix.yaml
python3 ci/matrix.py list                                     # maintained images (--all adds frozen)
./scripts/build-local.sh 8.4-node24-alpine                    # build and test one image
./scripts/build-local.sh 8.4-node24-alpine --with-parents     # build its parents locally first
python3 ci/matrix.py plan --mode push --base-ref origin/main  # what CI would build
```

Local builds are loaded into Docker and never pushed.

### Set up the repository (once)

1. Add the Actions secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` (a Docker Hub access token
   with read and write access).
2. *Settings → General*: enable *Allow auto-merge*.
3. Add a ruleset on `main` that requires the `build-result` status check.
4. Install the [Renovate](https://github.com/apps/renovate) GitHub App on the repository.
5. Run the build workflow by hand with `images: all` and `include_frozen` ticked.

## License

The files in this repository are under the [MIT License](LICENSE). The images also contain
software under its own licenses (PHP, Node.js, Debian, Alpine, ...).
