FROM node:22-alpine
WORKDIR /app
COPY blind-router/package.json blind-router/package-lock.json ./
RUN npm ci --omit=dev
COPY blind-router/src ./src
RUN mkdir -p /data && chown node:node /data
ENV NODE_ENV=production
ENV PORT=8640
ENV USAGE_FILE=/data/usage.json
USER node
EXPOSE 8640
CMD ["node", "src/index.js"]
