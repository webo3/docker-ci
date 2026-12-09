# Minimal rsync/ssh image for deploy steps.
FROM alpine:3.25.0

RUN apk upgrade --no-cache \
    && apk add --no-cache bash rsync openssh
