FROM node:22-alpine
# 镜像内目录与仓库一致，src/index.js 里的 ../../shared 才能解析到同一份协议。
WORKDIR /app
COPY tee-enclave-mock/package.json tee-enclave-mock/package-lock.json ./tee-enclave-mock/
RUN cd tee-enclave-mock && npm ci --omit=dev
COPY tee-enclave-mock/src ./tee-enclave-mock/src
COPY shared ./shared
COPY trust ./trust
RUN apk add --no-cache python3
ENV NODE_ENV=production
ENV PORT=8641
ENV PIN_FILE=/app/trust/pinned-public.json
WORKDIR /app/tee-enclave-mock
EXPOSE 8641
USER node
CMD ["node", "src/index.js"]
