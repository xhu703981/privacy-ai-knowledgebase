/// <reference types="vite/client" />

declare module "@protocol" {
  export const REQUEST_INFO: string;
  export const RESPONSE_INFO: string;
  export function canonicalJson(value: unknown): string;
  export function bytesToB64(bytes: Uint8Array): string;
  export function b64ToBytes(b64: string): Uint8Array;
  export function sha256Hex(data: Uint8Array | string): Promise<string>;
  export function payloadBytes(payload: unknown): Uint8Array;
  export function generateEphemeral(): Promise<{
    privateKey: CryptoKey;
    publicRaw: Uint8Array;
    publicB64: string;
  }>;
  export function seal(input: {
    myPrivateKey: CryptoKey;
    theirPublicRaw: Uint8Array;
    payload: unknown;
    aadBytes: Uint8Array;
    infoLabel: string;
  }): Promise<{ nonce: string; ciphertext: string }>;
  export function openSeal(input: {
    myPrivateKey: CryptoKey;
    theirPublicRaw: Uint8Array;
    nonceB64: string;
    ciphertextB64: string;
    aadBytes: Uint8Array;
    infoLabel: string;
  }): Promise<{
    content: string;
    model: string;
    provider: string;
    stub: boolean;
    calledUpstream?: boolean;
    inferenceMode?: string;
  }>;
  export function receiptDigest(receipt: { body: unknown; signature: string }): Promise<string>;
  export function simulatedTxHash(receiptSha256: string): Promise<string>;
  export function compareAnchor(
    receipt: { body: unknown; signature: string },
    record: { receiptSha256?: string; txHash?: string; mode?: string } | null,
  ): Promise<"verified" | "mismatch" | "missing">;
  export function verifyAttestation(
    report: AttestationReport,
    pin: TrustPin,
  ): Promise<{ ok: true; publicKey: string; hardwareFingerprint: string } | { ok: false; reason: string }>;
  export function verifyReceipt(
    receipt: ReceiptEnvelope,
    pin: TrustPin,
    expected?: { promptSha256?: string; completionSha256?: string },
  ): Promise<{ ok: true; body: ReceiptBody } | { ok: false; reason: string }>;
}

declare module "@chutes-bind" {
  export function expectedReportData(attestationNonce: string, e2ePubkeyB64: string): Promise<string>;
  export function extractReportDataHex(quoteBytes: Uint8Array): string;
  export function debugDisabledFromAttributes(tdAttributesHex: string): boolean | null;
  export function decideInstance(input: {
    confidentialCompute?: boolean;
    inFailedList?: boolean;
    attestationNonce?: string;
    e2ePubkeyB64?: string;
    quoteBytes?: Uint8Array<ArrayBufferLike>;
    dcapRan?: boolean;
    dcapStatus?: string;
    debugDisabled?: boolean | null;
    gpuRan?: boolean;
    gpuOk?: boolean;
    rsa?: string;
  }): Promise<{
    accepted: boolean;
    reasons: string[];
    reportDataHex: string;
    expectedReportData: string;
    bindingMatch: boolean;
  }>;
  export function chutesForwardRecord(fields: {
    forwardId: string;
    requestSha256: string;
    responseSha256: string;
    instanceId: string;
    chuteId: string;
  }): {
    type: string;
    forwardId: string;
    requestSha256: string;
    responseSha256: string;
    instanceId: string;
    chuteId: string;
  };
  export function compareChutesAnchor(
    record: {
      type: string;
      forwardId: string;
      requestSha256: string;
      responseSha256: string;
      instanceId: string;
      chuteId: string;
    },
    stored: { receiptSha256?: string; txHash?: string; mode?: string } | null,
  ): Promise<"verified" | "mismatch" | "missing">;
}

declare module "@chutes-e2ee" {
  export function buildE2eeRequest(
    e2ePubkeyB64: string,
    payload: { model: string; stream: false; messages: Array<{ role: string; content: string }> },
  ): Promise<{ blob: Uint8Array; responseSecretKey: Uint8Array }>;
  export function decryptE2eeResponse(blob: Uint8Array, responseSecretKey: Uint8Array): Promise<unknown>;
  export function e2eeCompletionText(payload: unknown): string;
}

declare module "@rag" {
  export function chunkText(text: string, source: string): KnowledgeChunk[];
  export function retrieve(query: string, chunks: KnowledgeChunk[], topK?: number): RetrievedChunk[];
}

type TrustPin = {
  seedId: string;
  note?: string;
  encryptionAlgorithm: string;
  encryptionPublicKey: string;
  verifyingKey: string;
  mrEnclave: string;
  mrSigner: string;
  hardwareFingerprint: string;
  measurementDescriptor: string;
  signerDescriptor: string;
};

type AttestationReport = {
  signature: string;
  encryptionPublicKey: string;
  verifyingKey: string;
  hardwareFingerprint: string;
  mrEnclave: string;
  mrSigner: string;
  issuedAt: string;
  expiresAt: string;
  reportId: string;
  teeType: string;
  encryptionAlgorithm: string;
  quote?: { format?: string; body?: string };
  [key: string]: unknown;
};

type ReceiptBody = {
  v: number;
  type: string;
  receiptId: string;
  requestId: string;
  issuedAt: string;
  tenantId: string;
  model: string;
  provider: string;
  stream: boolean;
  zeroRetention: boolean;
  plaintextPersisted: boolean;
  retentionPolicy: string;
  promptSha256: string;
  completionSha256: string;
  requestCiphertextSha256: string;
  calledUpstream?: boolean;
  inferenceMode?: string;
  attempted?: string;
};

type ReceiptEnvelope = {
  body: ReceiptBody;
  signature: string;
};

type KnowledgeChunk = {
  id: string;
  source: string;
  text: string;
};

type RetrievedChunk = KnowledgeChunk & {
  score: number;
  hits: number;
};
