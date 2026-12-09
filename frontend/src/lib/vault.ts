export type VaultStatus = {
  initialized: boolean;
  unlocked: boolean;
  workspaceCount: number;
  documentCount: number;
  encryptionMode: string;
};

export type Workspace = {
  id: string;
  name: string;
  documentCount: number;
};

export type VaultDocument = {
  id: string;
  workspaceId: string;
  filename: string;
  chunkCount: number;
  docSha256: string;
  byteLength: number;
};

export type RetrievedChunk = {
  chunk_id: string;
  document_id: string;
  filename: string;
  location: string;
  score: number;
  chunk_sha256: string;
  text: string;
  retrieval_mode?: string;
  bm25_score?: number;
  semantic_score?: number;
};

export type RetrievalResult = {
  chunks: RetrievedChunk[];
  minCosine: number | null;
  filteredChunks: number;
};

export class VaultLockedError extends Error {
  constructor() {
    super("The vault is locked.");
    this.name = "VaultLocked";
  }
}

export const SEEDED_WORKSPACES: Workspace[] = [
  { id: "general", name: "General", documentCount: 0 },
  { id: "legal", name: "Legal", documentCount: 0 },
  { id: "finance", name: "Finance", documentCount: 0 },
];

let sessionToken: string | null = null;

function clearSession(): void {
  sessionToken = null;
}

function withAuth(init: RequestInit = {}): RequestInit {
  const headers = new Headers(init.headers);
  if (sessionToken) headers.set("Authorization", `Bearer ${sessionToken}`);
  return { ...init, headers };
}

function noteAuth(response: Response): void {
  if (response.status === 401) clearSession();
}

async function readError(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: { error?: string; message?: string } | string };
    if (typeof body.detail === "string") return body.detail;
    if (body.detail?.message) return body.detail.message;
    if (body.detail?.error === "scanned_pdf_unsupported") {
      return "This PDF has no extractable text. Scanned image PDFs are not indexed.";
    }
    if (body.detail?.error === "bad-passphrase") return "The passphrase was not accepted.";
    if (body.detail?.error === "already-initialized") return "This vault is already created.";
    if (body.detail?.error) return body.detail.error;
  } catch {
    /* ignore */
  }
  return `The vault returned HTTP ${response.status}.`;
}

export async function fetchVaultStatus(vaultUrl: string): Promise<VaultStatus> {
  const response = await fetch(`${vaultUrl}/vault/status`, { cache: "no-store" });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as VaultStatus;
}

export async function initVault(vaultUrl: string, passphrase: string): Promise<VaultStatus> {
  const response = await fetch(`${vaultUrl}/vault/init`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ passphrase }),
  });
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as VaultStatus;
}

export async function unlockVault(vaultUrl: string, passphrase: string): Promise<VaultStatus> {
  const response = await fetch(`${vaultUrl}/vault/unlock`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ passphrase }),
  });
  if (!response.ok) {
    noteAuth(response);
    throw new Error(await readError(response));
  }
  const body = (await response.json()) as VaultStatus & { token?: string };
  if (typeof body.token !== "string" || body.token.length < 16) {
    clearSession();
    throw new Error("The vault did not open a session.");
  }
  sessionToken = body.token;
  return {
    initialized: body.initialized,
    unlocked: body.unlocked,
    workspaceCount: body.workspaceCount,
    documentCount: body.documentCount,
    encryptionMode: body.encryptionMode,
  };
}

export async function lockVault(vaultUrl: string): Promise<VaultStatus> {
  const response = await fetch(`${vaultUrl}/vault/lock`, withAuth({ method: "POST" }));
  clearSession();
  noteAuth(response);
  if (response.status === 423) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as VaultStatus;
}

export async function fetchWorkspaces(vaultUrl: string): Promise<Workspace[]> {
  const response = await fetch(`${vaultUrl}/workspaces`, withAuth({ cache: "no-store" }));
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  const body = (await response.json()) as { workspaces: Workspace[] };
  return body.workspaces;
}

export async function createWorkspace(vaultUrl: string, name: string): Promise<Workspace> {
  const response = await fetch(
    `${vaultUrl}/workspaces`,
    withAuth({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    }),
  );
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as Workspace;
}

export async function fetchDocuments(vaultUrl: string, workspaceId: string): Promise<VaultDocument[]> {
  const response = await fetch(
    `${vaultUrl}/documents?workspace_id=${encodeURIComponent(workspaceId)}`,
    withAuth({ cache: "no-store" }),
  );
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  const body = (await response.json()) as { documents: VaultDocument[] };
  return body.documents;
}

export async function uploadDocument(vaultUrl: string, workspaceId: string, file: File): Promise<VaultDocument> {
  const form = new FormData();
  form.set("workspace_id", workspaceId);
  form.set("file", file);
  const response = await fetch(
    `${vaultUrl}/documents`,
    withAuth({ method: "POST", body: form, signal: AbortSignal.timeout(60000) }),
  );
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  return (await response.json()) as VaultDocument;
}

export async function deleteDocument(vaultUrl: string, documentId: string): Promise<void> {
  const response = await fetch(
    `${vaultUrl}/documents/${encodeURIComponent(documentId)}`,
    withAuth({ method: "DELETE" }),
  );
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
}

export type AskResult = RetrievalResult & {
  answer: string;
  model: string;
};

export async function askVault(
  vaultUrl: string,
  workspaceId: string,
  query: string,
  chutesApiKey: string,
  topK = 4,
): Promise<AskResult> {
  const response = await fetch(
    `${vaultUrl}/ask`,
    withAuth({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        workspace_id: workspaceId,
        query,
        top_k: topK,
        chutes_api_key: chutesApiKey,
      }),
      signal: AbortSignal.timeout(120000),
    }),
  );
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  const body = (await response.json()) as {
    answer?: string;
    model?: string;
    chunks?: RetrievedChunk[];
    min_cosine?: unknown;
    filtered_chunks?: unknown;
  };
  return {
    answer: body.answer || "",
    model: body.model || "",
    chunks: body.chunks || [],
    minCosine: typeof body.min_cosine === "number" ? body.min_cosine : null,
    filteredChunks: typeof body.filtered_chunks === "number" ? body.filtered_chunks : 0,
  };
}

export async function retrieveChunks(vaultUrl: string, workspaceId: string, query: string, topK = 4): Promise<RetrievalResult> {
  const response = await fetch(
    `${vaultUrl}/retrieve`,
    withAuth({
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workspace_id: workspaceId, query, top_k: topK }),
      signal: AbortSignal.timeout(30000),
    }),
  );
  noteAuth(response);
  if (response.status === 423 || response.status === 401) throw new VaultLockedError();
  if (!response.ok) throw new Error(await readError(response));
  const body = (await response.json()) as {
    chunks?: RetrievedChunk[];
    min_cosine?: unknown;
    filtered_chunks?: unknown;
  };
  return {
    chunks: body.chunks || [],
    minCosine: typeof body.min_cosine === "number" ? body.min_cosine : null,
    filteredChunks: typeof body.filtered_chunks === "number" ? body.filtered_chunks : 0,
  };
}

export function passageBlock(chunks: RetrievedChunk[]): string {
  if (!chunks.length) return "No passages were retrieved for this workspace.";
  return chunks
    .map(
      (chunk, index) =>
        `--- passage ${index + 1} | ${chunk.filename} | ${chunk.location} | ${chunk.chunk_sha256} | ${chunk.score.toFixed(2)} ---\n${chunk.text}`,
    )
    .join("\n\n");
}
