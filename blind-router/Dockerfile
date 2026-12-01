FROM node:22-alpine
# Keep the repo layout so src/anchor.js can resolve ../../shared to the same digest helpers.
WORKDIR /app
COPY blind-router/package.json blind-router/package-lock.json ./blind-router/
RUN cd blind-router && npm ci --omit=dev
COPY blind-router/src ./blind-router/src
COPY shared ./shared
RUN mkdir -p /data && chown node:node /data
ENV NODE_ENV=production
ENV PORT=8640
ENV USAGE_FILE=/data/usage.json
ENV ANCHOR_LEDGER=/data/anchor-ledger.json
WORKDIR /app/blind-router
USER node
EXPOSE 8640
CMD ["node", "src/index.js"]
