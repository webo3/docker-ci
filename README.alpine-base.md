# webo3/alpine-base

Alpine Linux with common CI tools. Built for `linux/amd64` and `linux/arm64`. It is the base of
the [`webo3/php`](https://hub.docker.com/r/webo3/php) Alpine images.

Source: [github.com/webo3/docker-ci](https://github.com/webo3/docker-ci)

## Tags

| Tag | Status |
|---|---|
| `3.25` | Maintained |
| `3.24`, `latest` | Maintained |
| `3.22` | Maintained |
| `3.20`, `3.16`, `3.15`, `3.12` | No longer updated |

Maintained tags are rebuilt for every Alpine point release, and weekly for security fixes.

## Included

bash (default shell), git, rsync, ssh, curl, wget, openssl, gnupg, ca-certificates, tar, gzip,
bzip2, brotli, unzip and aws-cli. The working directory is `/app`.

## How to

### Use it in CI

```yaml
deploy:
  image: webo3/alpine-base:3.24
  script:
    - aws s3 sync ./dist s3://my-bucket
    - rsync -avz ./files user@server:/path/
```

### Build on it

```dockerfile
FROM webo3/alpine-base:3.24
RUN apk add --no-cache python3
```
