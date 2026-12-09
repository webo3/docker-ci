# webo3/php

PHP images for CI pipelines: PHP-FPM with common extensions and Composer, on Debian or Alpine,
optionally with Node.js. Built for `linux/amd64` and `linux/arm64`.

Source: [github.com/webo3/docker-ci](https://github.com/webo3/docker-ci)

## Tags

| Tag | Example | Contents |
|---|---|---|
| `<php>` | `8.4` | PHP on Debian |
| `<php>-trixie` | `8.4-trixie` | PHP on Debian 13 (trixie) |
| `<php>-alpine` | `8.4-alpine` | PHP on Alpine |
| `<php>-node<node>` | `8.4-node24` | PHP and Node.js on Debian |
| `<php>-node<node>-trixie` | `8.4-node24-trixie` | PHP and Node.js on Debian 13 (trixie) |
| `<php>-node<node>-alpine` | `8.4-node24-alpine` | PHP and Node.js on Alpine |
| `latest` | | Newest PHP on Debian |

Maintained tags are rebuilt for every PHP and Node.js patch release, and weekly for OS security
fixes. The Debian tags without a suffix (`8.4`, `8.4-node24`) are on Debian 12 (bookworm).

| PHP | Debian 12 | Debian 13 | Alpine | Node.js |
|---|---|---|---|---|
| 8.6 | | ✓ | ✓ | 22, 24, 26 |
| 8.5 | ✓ | ✓ | ✓ | 22, 24, 26 |
| 8.4 | ✓ | ✓ | ✓ | 22, 24, 26 |
| 8.3 | ✓ | | ✓ | 22 |
| 8.2 | ✓ | | | 22 |

PHP 8.6 is only built on Debian 13, so its tags without a suffix (`8.6`, `8.6-node24`) are on
trixie. PHP 8.6 Alpine images are on Alpine 3.25; PHP 8.3 to 8.5 on Alpine 3.24.

Older tags (PHP 5.6 to 8.1, `8.2-alpine`, Node.js 16 to 20) are still available but no longer
updated.

## Included

- **Extensions:** pdo_mysql, pdo_pgsql, pgsql, sodium, intl, gd, zip, bz2, exif, gmp, bcmath,
  soap, pcntl, redis, apcu, igbinary, memcached, imagick, xdebug, plus PHP's bundled ones
  (mbstring, curl, xml, opcache, ...)
- **Tools:** Composer 2, `install-php-extensions`, MySQL client, git, rsync, ssh, curl, wget,
  aws-cli
- **Node.js tags:** node, npm, npx, yarn 1.x
- **Settings:** `memory_limit=512M`; OPcache on; errors logged, not displayed; Xdebug off

## How to

### Use it in CI

```yaml
test:
  image: webo3/php:8.4-node24
  script:
    - composer install
    - npm ci && npm run build
    - vendor/bin/phpunit
```

### Turn on Xdebug

Xdebug is installed but off (`XDEBUG_MODE=off`). Turn it on per command:

```bash
XDEBUG_MODE=coverage vendor/bin/phpunit --coverage-text
```

### Add an extension

```dockerfile
FROM webo3/php:8.4
RUN install-php-extensions mongodb
```

See the [supported extensions](https://github.com/mlocati/docker-php-extension-installer#supported-php-extensions).

### Pick Debian or Alpine

Debian is the safer default. Alpine images are smaller but use musl instead of glibc.
