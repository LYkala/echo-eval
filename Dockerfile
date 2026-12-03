FROM node:22-bookworm-slim AS build
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build && npm prune --omit=dev

FROM node:22-bookworm-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates python3 python3-venv ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/echo-eval \
    && /opt/echo-eval/bin/pip install --no-cache-dir edge-tts openpyxl PyYAML
COPY --from=build /app/web ./web
COPY src ./src
COPY scripts ./scripts
COPY cases ./cases
COPY assets ./assets
COPY configs/packages.yaml ./configs/packages.yaml
COPY configs/device.yaml.example ./configs/device.yaml
COPY configs/model.yaml.example ./configs/model.yaml
RUN mkdir -p /app/artifacts /app/assets/tts_library \
    && chown -R node:node /app/artifacts /app/assets/tts_library
ENV NODE_ENV=production ECHO_EVAL_MODE=cloud ECHO_EVAL_ROOT=/app ECHO_EVAL_PYTHON=/opt/echo-eval/bin/python PYTHONDONTWRITEBYTECODE=1
USER node
WORKDIR /app/web
EXPOSE 59371
CMD ["node", "node_modules/next/dist/bin/next", "start", "-H", "0.0.0.0", "-p", "59371"]
