#!/usr/bin/env bash
# Smoke-test one built image. Exits non-zero if any check fails.
#
# Usage: ci/smoke-test.sh IMAGE KIND
#   KIND             base | standalone | php | php-node
# Environment (all optional; CI and build-local fill them from build-matrix.yaml):
#   EXPECT_PHP       PHP version the image must report (8.4.28 exact, or 8.4 as a prefix)
#   EXPECT_NODE      Node.js version the image must report (same rules)
#   SKIP_EXTENSIONS  Space-separated PHP extensions not to require
#   SMOKE            Standalone images: shell command that must succeed
#   PLATFORM         Passed to `docker run --platform`
set -euo pipefail

IMAGE=${1:?usage: smoke-test.sh IMAGE KIND}
KIND=${2:?usage: smoke-test.sh IMAGE KIND}

# Keep in sync with the install-php-extensions list in Dockerfile.*-php.
PHP_EXTENSIONS="pdo_pgsql pgsql sodium pdo_mysql intl gd zip bz2 exif gmp bcmath soap pcntl
                redis apcu igbinary memcached imagick xdebug"

FAILURES=0

run() {
    docker run --rm ${PLATFORM:+--platform "$PLATFORM"} --entrypoint sh "$IMAGE" -c "$1"
}

pass() { printf '  ok    %-11s %s\n' "$1" "$2"; }
fail() { printf '  FAIL  %-11s %s\n' "$1" "$2"; FAILURES=$((FAILURES + 1)); }

# check LABEL COMMAND: the command must exit 0; its first output line is shown.
check() {
    local out
    if out=$(run "$2" 2>&1); then
        pass "$1" "$(head -n 1 <<<"$out")"
    else
        fail "$1" "$(tr '\n' ' ' <<<"$out")"
    fi
}

# check_version LABEL ACTUAL EXPECTED: exact match, or EXPECTED is a dotted prefix.
check_version() {
    if [[ -z "$3" || "$2" == "$3" || "$2" == "$3".* ]]; then
        pass "$1" "$2${3:+ (expected $3)}"
    else
        fail "$1" "got '$2', expected $3"
    fi
}

check_php() {
    local version modules missing=()
    version=$(run 'php -r "echo PHP_VERSION;"' 2>&1) || { fail php "$version"; return; }
    check_version php "$version" "${EXPECT_PHP:-}"

    modules=$(run 'php -m' 2>&1 | tr '[:upper:]' '[:lower:]') || { fail extensions "php -m failed"; return; }
    for ext in $PHP_EXTENSIONS; do
        [[ " ${SKIP_EXTENSIONS:-} " == *" $ext "* ]] && continue
        grep -qx "$ext" <<<"$modules" || missing+=("$ext")
    done
    if ((${#missing[@]})); then
        fail extensions "missing: ${missing[*]}"
    else
        pass extensions "all required extensions loaded"
    fi

    check xdebug-off 'test "$XDEBUG_MODE" = off && echo "XDEBUG_MODE=off"'
    check composer 'composer --version 2>/dev/null'
    check mysql 'mysql --version 2>/dev/null'
}

check_node() {
    local version
    version=$(run 'node -v' 2>&1) || { fail node "$version"; return; }
    check_version node "${version#v}" "${EXPECT_NODE:-}"
    check npm 'npm -v'
    check npx 'npx -v'
    check yarn 'yarn -v'
}

echo "Smoke test: $IMAGE ($KIND${PLATFORM:+, $PLATFORM})"
check os '. /etc/os-release && echo "$PRETTY_NAME"'

case "$KIND" in
    base)
        check bash 'bash --version'
        check git 'git --version'
        check rsync 'rsync --version'
        check ssh 'ssh -V 2>&1'
        check curl 'curl --version'
        check aws 'aws --version'
        ;;
    php)
        check_php
        ;;
    php-node)
        check_php
        check_node
        ;;
    standalone)
        check smoke "${SMOKE:?SMOKE must be set for standalone images}"
        ;;
    *)
        echo "unknown kind: $KIND" >&2
        exit 2
        ;;
esac

if ((FAILURES)); then
    echo "$FAILURES check(s) failed for $IMAGE" >&2
    exit 1
fi
echo "All checks passed for $IMAGE"
