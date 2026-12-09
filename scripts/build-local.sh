#!/usr/bin/env bash
# Build one image from build-matrix.yaml for this machine's platform, load it into the
# local Docker engine and smoke-test it. Never pushes: publishing is done by CI only.
#
#   ./scripts/build-local.sh 8.4-node24-alpine                 # parents pulled from Docker Hub
#   ./scripts/build-local.sh 8.4-node24-alpine --with-parents  # build base + php locally first
#   ./scripts/build-local.sh 8.4 --platform linux/amd64 --dry-run
#
# Requires Docker with buildx, Python 3, and PyYAML or yq.
exec python3 "$(dirname "$0")/../ci/matrix.py" build-local "$@"
