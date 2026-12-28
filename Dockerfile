FROM node:22.21.1-bookworm-slim AS assets
WORKDIR /assets
COPY console/package.json console/yarn.lock ./
RUN yarn install --frozen-lockfile --ignore-scripts --non-interactive
COPY console/ ./
RUN yarn build && node -e "const text = require('node:child_process').execFileSync('yarn', ['--silent', '--offline', 'licenses', 'generate-disclaimer', '--production']); if (!text.length) throw Error('empty license list'); require('node:fs').writeFileSync('console-licenses.txt', text)"

FROM python:3.11.14-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/state
WORKDIR /app
RUN mkdir -p /state/store && chown -R 10001:10001 /state

FROM base AS engine
COPY mcp-server/requirements.lock .
RUN pip install --disable-pip-version-check --no-cache-dir -r requirements.lock
COPY --chmod=644 LICENSE THIRD_PARTY_NOTICES ./
COPY --chmod=644 mcp-server/server.py mcp-server/snapshot.py mcp-server/providers.py mcp-server/inventory.py mcp-server/transfer.py ./
USER 10001:10001
CMD ["python", "server.py"]

FROM base AS gateway
COPY gateway/requirements.lock .
RUN pip install --disable-pip-version-check --no-cache-dir -r requirements.lock
COPY --chmod=644 LICENSE THIRD_PARTY_NOTICES ./
COPY gateway/gateway.py gateway/access.py gateway/directory_store.py gateway/export_queue.py ./
COPY gateway/migrations/ migrations/
COPY --from=assets /assets/dist/ /app/console/
COPY --from=assets /assets/console-licenses.txt /app/licenses/console.txt
COPY --from=assets /assets/node_modules/lucide-react/LICENSE /app/licenses/lucide-react.txt
COPY --from=assets /assets/node_modules/marked/LICENSE.md /app/licenses/marked.md
ENV MUSERECALL_CONSOLE=/app/console
RUN chmod -R a+rX /app
USER 10001:10001
CMD ["python", "gateway.py"]
