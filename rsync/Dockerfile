# Minimal rsync/ssh image for deploy steps.
FROM alpine:3.24.4

RUN apk upgrade --no-cache \
    && apk add --no-cache bash rsync openssh
