FROM alpine:3.24

RUN apk add --no-cache socat

USER 65534:65534

ENTRYPOINT ["socat", "TCP-LISTEN:11434,reuseaddr,fork", "UNIX-CONNECT:/run/model-gateway/ollama.sock"]
