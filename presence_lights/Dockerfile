FROM alpine:3.20

# Single-process Python add-on. py3-aiohttp comes from the Alpine community
# repo (enabled by default in the official Alpine image) so we avoid a pip
# build toolchain entirely.
RUN apk add --no-cache python3 py3-aiohttp tzdata

COPY app /app
WORKDIR /app

CMD ["python3", "-u", "main.py"]
