# Twiggy Genie Web Frontend — Production Multi-Stage Dockerfile (Node.js 24)
# Build context: ./apps/web
# Never bake secrets, .env.local files, SESSION_COOKIE_SECRET, or API keys into image layers.

FROM node:24.15.0-alpine AS deps

WORKDIR /app

# Install dependencies reproducibly from lockfile (devDependencies required for `next build`).
COPY package.json package-lock.json ./
RUN npm ci


FROM node:24.15.0-alpine AS builder

ENV NEXT_TELEMETRY_DISABLED=1 \
    NODE_ENV=production

WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Runtime env vars (BACKEND_API_URL, SESSION_COOKIE_SECRET, APP_ORIGIN) are validated lazily
# per request and must NOT be passed as build args or embedded in image layers.
RUN npm run build


FROM node:24.15.0-alpine AS runner

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

WORKDIR /app

# Create dedicated non-root user and group (no login shell, fixed UID/GID matching backend).
RUN addgroup --system --gid 10001 nodejs && \
    adduser --system --uid 10001 --ingroup nodejs --no-create-home --shell /sbin/nologin nextjs

# Copy only Next.js standalone server output and static assets.
# Note: apps/web currently has no public/ directory; add a COPY line here if static files are added later.
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

# Explicit writable cache directory for runtime use with a read-only root filesystem.
RUN mkdir -p /app/.next/cache && \
    chown -R nextjs:nodejs /app/.next/cache && \
    chmod 0750 /app/.next/cache

USER nextjs:nodejs

EXPOSE 3000

# Probes the statically prerendered home route so health checks do not depend on backend/DB secrets.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/').then(r => process.exit(r.status < 500 ? 0 : 1)).catch(() => process.exit(1))"]

# Exec form ensures node receives SIGTERM directly for graceful shutdown.
CMD ["node", "server.js"]
