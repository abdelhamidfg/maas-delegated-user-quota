FROM registry.access.redhat.com/ubi9/nodejs-22 AS build
WORKDIR /opt/app-root/src
COPY --chown=1001:0 package*.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

FROM registry.access.redhat.com/ubi9/nodejs-22-minimal
WORKDIR /opt/app-root/src
COPY --from=build --chown=1001:0 /opt/app-root/src/node_modules ./node_modules
COPY --chown=1001:0 package.json ./
COPY --chown=1001:0 app.js config.js maas.js quota.js server.js telemetry.js ./
COPY --chown=1001:0 public/ ./public/
USER 1001
EXPOSE 8080
CMD ["node", "server.js"]
