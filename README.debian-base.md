# webo3/debian-base

Debian slim with common CI tools. Built for `linux/amd64` and `linux/arm64`. It is the base of
the [`webo3/php`](https://hub.docker.com/r/webo3/php) Debian images.

Source: [github.com/webo3/docker-ci](https://github.com/webo3/docker-ci)

## Tags

| Tag | Debian | Status |
|---|---|---|
| `trixie` | 13 | Maintained |
| `bookworm`, `latest` | 12 | Maintained |
| `bullseye` | 11 | No longer updated |
| `buster` | 10 | No longer updated |
| `stretch` | 9 | No longer updated |

`trixie` and `bookworm` are rebuilt for every Debian point release, and weekly for security fixes. The older
tags install packages from `archive.debian.org`.

## Included

bash (default shell), git, rsync, ssh client, curl, wget, openssl, gnupg, ca-certificates, tar,
gzip, bzip2, brotli, unzip and AWS CLI v2. The working directory is `/app`.

## How to

### Use it in CI

```yaml
deploy:
  image: webo3/debian-base:bookworm
  script:
    - aws s3 sync ./dist s3://my-bucket
    - rsync -avz ./files user@server:/path/
```

### Build on it

```dockerfile
FROM webo3/debian-base:bookworm
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
```
