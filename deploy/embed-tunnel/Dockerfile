# /recall: forwards the GPU host's loopback-only query embedding service into the compose network over SSH,
# the one path the tailnet allows from the bot host to the GPU host.
FROM alpine:3.21
RUN apk add --no-cache openssh-client && adduser -D tunnel
USER tunnel
ENTRYPOINT ["sh", "-c", "exec ssh -N -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 0.0.0.0:8460:127.0.0.1:8460 \"$GPU_SSH\""]
