FROM node:22-bookworm-slim
# Keep the repo layout so src/index.js can resolve ../../shared to the same protocol.
# Python packages are the attestation and ML-KEM tools used by 8641. They are not installed on the router.
WORKDIR /app
RUN printf 'Acquire::Retries "5";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\nAcquire::ForceIPv4 "true";\n' > /etc/apt/apt.conf.d/99timeout \
  && apt-get update \
  && apt-get install -y --no-install-recommends python3 python3-pip python3-venv ca-certificates \
  && rm -rf /var/lib/apt/lists/*
COPY tee-enclave-mock/requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/verifier \
  && /opt/verifier/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
  && chmod -R a+rX /opt/verifier
COPY tee-enclave-mock/package.json tee-enclave-mock/package-lock.json ./tee-enclave-mock/
RUN cd tee-enclave-mock && npm ci --omit=dev
COPY tee-enclave-mock/src ./tee-enclave-mock/src
COPY shared ./shared
COPY trust ./trust
ENV NODE_ENV=production
ENV PORT=8641
ENV PIN_FILE=/app/trust/pinned-public.json
ENV PYTHON=/opt/verifier/bin/python
WORKDIR /app/tee-enclave-mock
EXPOSE 8641
USER node
CMD ["node", "src/index.js"]
