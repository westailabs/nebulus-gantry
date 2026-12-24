# Static frontend build served by unprivileged nginx on port 8080.
# Build context is the repository root:
#   docker build -f deploy/web/Dockerfile .
FROM node:20-slim AS build

WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
# Same-origin API calls: nginx proxies /api/ to gantry-api, so no absolute URL is baked in.
ENV VITE_API_URL=
RUN npm run build


FROM nginxinc/nginx-unprivileged:alpine

COPY deploy/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 8080

USER 101

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/nginx-health || exit 1
