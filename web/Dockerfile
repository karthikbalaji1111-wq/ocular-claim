FROM node:22-alpine AS build
WORKDIR /app
COPY package*.json ./
ARG REQUIRE_LOCKS=0
RUN if [ -f package-lock.json ]; then npm ci; \
    elif [ "$REQUIRE_LOCKS" = "0" ]; then npm install --no-audit --no-fund; \
    else echo "Missing package-lock.json" >&2 && exit 1; fi
COPY . .
ARG VITE_DEMO=false
ENV VITE_DEMO=$VITE_DEMO
RUN npm run build

FROM ghcr.io/nginx/nginx-unprivileged:1.30.9-alpine-slim@sha256:724b24441f3c0fd23b91bfcdb046038729a8662826745c1ef6e450fea87573c9
USER root
RUN apk upgrade --no-cache busybox busybox-binsh ssl_client
USER 101:101
ENV NGINX_ENVSUBST_FILTER="^OIDC_BROWSER_ORIGIN$" OIDC_BROWSER_ORIGIN=""
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
