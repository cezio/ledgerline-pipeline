# syntax=docker/dockerfile:1
# Build from this folder:  docker build -t ledgerline-frontend frontend/

# ---------------------------------------------------------------- build the static app
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html vite.config.js ./
COPY src ./src
RUN npm test && npm run build

# ---------------------------------------------------------------- serve it
FROM nginx:1.27-alpine
# The backend the /api/ path is forwarded to. Override at run time: -e BACKEND_URL=http://host:8000
ENV BACKEND_URL=http://web:8000
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=120s --timeout=5s --start-period=5s --retries=3 \
    CMD wget -qO- http://127.0.0.1:8080/ >/dev/null || exit 1
