# syntax=docker/dockerfile:1

# Wenyro frontend: SvelteKit (adapter-node) served on :3000 behind Caddy.

FROM node:22-slim AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-fund --no-audit

FROM node:22-slim AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:22-slim AS run
WORKDIR /app
ENV NODE_ENV=production
ENV PORT=3000
# adapter-node runs `node build`; package.json + node_modules are part of its
# runtime contract (see @sveltejs/adapter-node docs).
COPY --from=build /app/package.json ./package.json
COPY --from=build /app/build ./build
COPY --from=build /app/static ./static
COPY --from=build /app/node_modules ./node_modules
EXPOSE 3000
USER node
CMD ["node", "build"]
