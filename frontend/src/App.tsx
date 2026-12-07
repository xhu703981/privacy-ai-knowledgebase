import { useEffect, useRef, useState } from "react";
import pin from "./trust/pinned-trust.json";
import {
  b64ToBytes,
  bytesToB64,
  compareAnchor,
  generateEphemeral,
  openSeal,
  payloadBytes,
  REQUEST_INFO,
  RESPONSE_INFO,
  seal,
  sha256Hex,
  verifyAttestation,
  verifyReceipt,
} from "@protocol";
import { chutesForwardRecord, compareChutesAnchor } from "@chutes-bind";
import { buildE2eeRequest, decryptE2eeResponse, e2eeCompletionText } from "@chutes-e2ee";
import { assessChutesVerify, type ChutesSession, type ChutesVerifyWire, type ChutesView } from "./chutes/verify";
import { loadConfig, type PublicConfig } from "./lib/config";
import {
  createWorkspace,
  deleteDocument,
  fetchDocuments,
  fetchVaultStatus,
  fetchWorkspaces,
  initVault,
  lockVault,
  passageBlock,
  retrieveChunks,
  type RetrievalResult,
  SEEDED_WORKSPACES,
  unlockVault,
  uploadDocument,
  VaultLockedError,
  type RetrievedChunk,
  type VaultDocument,
  type VaultStatus,
  type Workspace,
} from "./lib/vault";
import { Button } from "./components/ui/button";
import { Textarea } from "./components/ui/textarea";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle, DrawerContent } from "./components/ui/dialog";

/**
 * Enterprise workbench. The question and the retrieved passages are encrypted
 * in the browser. Cryptographic detail stays in the audit drawer.
 */

type LockState = "verifying" | "verified" | "failed";

type Provenance = {
  filename: string;
  location: string;
  chunk_sha256: string;
  bm25_score: number;
  semantic_score: number;
  score: number;
  retrieval_mode: string;
};

type Audit = {
  plain: string;
  ciphertext: string;
  txHash: string;
  anchorNote: string;
  anchorStatus: "verified" | "mismatch" | "missing";
  inferenceLabel: string;
  provenance: Provenance[];
  minCosine: number | null;
  filteredChunks: number;
  provider: "chutes" | "mock";
  fallback: boolean;
  promptTokens?: number;
  completionTokens?: number;
};

type UserItem = { id: string; role: "user"; content: string };
type AssistantItem = {
  id: string;
  role: "assistant";
  content?: string;
  withheld?: boolean;
  receiptOk?: boolean;
  audit?: Audit;
  sources?: { filename: string; location: string }[];
};
type ChatItem = UserItem | AssistantItem;

type Conversation = {
  id: string;
  title: string;
  items: ChatItem[];
};

type RemoteAttestation = {
  status?: string;
  source?: string;
  teeType?: string;
  digest?: string;
};

const SCENARIOS = [
  {
    id: "scenario-contract",
    title: "Contract Risk Review",
    detail: "Flag payment, breach, and confidentiality clauses for legal review",
    prompt: "Review the contract for payment, breach, and confidentiality clauses that need legal review.",
  },
  {
    id: "scenario-policy",
    title: "Policy & Compliance Q&A",
    detail: "Answer from the policy, with the page it came from",
    prompt: "What policy reference code is on file?",
  },
  {
    id: "scenario-finance",
    title: "Financial Sheet Lookup",
    detail: "Find a figure or reference code in the finance workspace",
    prompt: "Which finance reference code is recorded?",
  },
];

function freshConversation(): Conversation {
  return { id: crypto.randomUUID(), title: "New private chat", items: [] };
}

function inferenceLabel(body: ReceiptBody) {
  if (body.calledUpstream === true && body.inferenceMode === "phala-redpill") return "Called Phala RedPill";
  if (body.calledUpstream === true && body.inferenceMode === "near-ai") return "Called NEAR AI Cloud";
  if (body.calledUpstream === true) return "Called an external model";
  if (body.attempted) return "External model unreachable. Fell back to the demo stub.";
  return "Demo stub, no external model call";
}

function attestationLabel(report: AttestationReport | null) {
  const remote = report?.remoteAttestation as RemoteAttestation | undefined;
  if (!remote || remote.status === "not-configured") {
    return "mock-v1 demo attestation. No remote report was requested from Phala or NEAR.";
  }
  if (remote.status === "fetched") {
    const digest = remote.digest ? `, digest ${remote.digest.slice(0, 18)}` : "";
    return `Fetched a ${remote.source || "remote"} report (${remote.teeType || "remote"}${digest}). The encryption channel still uses the demo enclave key. The remote report is not the verification root.`;
  }
  return "The remote attestation was not retrieved. Fell back to mock-v1. The encryption channel still uses the demo enclave key.";
}

function anchorStatusText(status: Audit["anchorStatus"] | "none") {
  if (status === "verified") return "Verified";
  if (status === "mismatch") return "Mismatch";
  if (status === "missing") return "No anchor record";
  return "No anchor yet";
}

function provenanceOf(chunks: RetrievedChunk[]): Provenance[] {
  return chunks.map((chunk) => ({
    filename: chunk.filename,
    location: chunk.location,
    chunk_sha256: chunk.chunk_sha256,
    bm25_score: chunk.bm25_score ?? chunk.score,
    semantic_score: chunk.semantic_score ?? 0,
    score: chunk.score,
    retrieval_mode: chunk.retrieval_mode === "hybrid" ? "hybrid" : "bm25",
  }));
}

function retrievalModeLabel(mode: string | undefined) {
  return mode === "hybrid" ? "Hybrid: BM25 + Local ONNX" : "BM25 only";
}

function usageCounts(payload: unknown): { prompt?: number; completion?: number } {
  if (!payload || typeof payload !== "object") return {};
  const usage = (payload as { usage?: { prompt_tokens?: unknown; completion_tokens?: unknown } }).usage;
  const prompt = typeof usage?.prompt_tokens === "number" ? usage.prompt_tokens : undefined;
  const completion = typeof usage?.completion_tokens === "number" ? usage.completion_tokens : undefined;
  return { prompt, completion };
}

export function App() {
  const [config, setConfig] = useState<PublicConfig | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [lock, setLock] = useState<LockState>("verifying");
  const [report, setReport] = useState<AttestationReport | null>(null);
  const [teePublicKey, setTeePublicKey] = useState("");
  const [channelMode, setChannelMode] = useState<"enclave" | "chutes">("enclave");
  const [chutesSession, setChutesSession] = useState<ChutesSession | null>(null);
  const [chutesView, setChutesView] = useState<ChutesView | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>(() => [freshConversation()]);
  const [activeId, setActiveId] = useState("");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [chatError, setChatError] = useState("");
  const [chutesTurn, setChutesTurn] = useState<{
    attempts: number;
    servedInstance: string;
    attestMs: number;
    invokeMs: number;
  } | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedAudit, setSelectedAudit] = useState<Audit | null>(null);
  const [vault, setVault] = useState<VaultStatus | null>(null);
  const [vaultReachable, setVaultReachable] = useState(true);
  const [vaultOpen, setVaultOpen] = useState(false);
  const [passphrase, setPassphrase] = useState("");
  const [vaultError, setVaultError] = useState("");
  const [vaultWarning, setVaultWarning] = useState("");
  const [vaultBusy, setVaultBusy] = useState(false);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState("general");
  const [documents, setDocuments] = useState<VaultDocument[]>([]);
  const [creatingWorkspace, setCreatingWorkspace] = useState(false);
  const [workspaceName, setWorkspaceName] = useState("");
  const vaultEpoch = useRef(0);

  const active = conversations.find((item) => item.id === activeId) ?? conversations[0];
  const shownWorkspaces = workspaces.length ? workspaces : SEEDED_WORKSPACES;

  useEffect(() => {
    setActiveId((current) => current || conversations[0]?.id || "");
  }, [conversations]);

  const chutesFallback: ChutesView = {
    fingerprint: "Not established. Chutes mode is on, and the demo enclave key was not used.",
    detail: "Attestation did not finish.",
    claim: "Cryptographic attestation did not pass. Well-formed evidence is not a DCAP pass.",
    inference: "Chutes mode is on. Intel TDX and NVIDIA attestation did not finish. No model was called.",
    passed: false,
  };

  async function bootstrapMock(activeConfig: PublicConfig) {
    const response = await fetch(`${activeConfig.teeUrl}/v1/attestation`, { cache: "no-store" });
    if (!response.ok) throw new Error("attestation-unavailable");
    const attestation = (await response.json()) as AttestationReport;
    setReport(attestation);
    const verdict = await verifyAttestation(attestation, pin);
    if (!verdict.ok) {
      setLock("failed");
      return;
    }
    setTeePublicKey(verdict.publicKey);
    setLock("verified");
  }

  async function attestChutes(activeConfig: PublicConfig, exclude: ReadonlySet<string>) {
    const nonce = [...crypto.getRandomValues(new Uint8Array(32))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
    const response = await fetch(`${activeConfig.teeUrl}/v1/chutes/verify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      cache: "no-store",
      body: JSON.stringify({ attestationNonce: nonce, excludeInstanceIds: [...exclude] }),
      signal: AbortSignal.timeout(180000),
    });
    const body = (await response.json()) as ChutesVerifyWire;
    return assessChutesVerify(nonce, body, exclude);
  }

  async function bootstrapChutes(activeConfig: PublicConfig) {
    const assessed = await attestChutes(activeConfig, new Set());
    setChutesView(assessed.view);
    setChutesSession(assessed.session);
    setLock(assessed.accepted ? "verified" : "failed");
  }

  async function bootstrap(activeConfig: PublicConfig) {
    setLock("verifying");
    setTeePublicKey("");
    setReport(null);
    setChutesSession(null);
    setChutesView(null);
    setChannelMode("enclave");
    try {
      const channelRes = await fetch(`${activeConfig.teeUrl}/v1/channel`, { cache: "no-store" });
      if (!channelRes.ok) throw new Error("channel-unavailable");
      const channel = (await channelRes.json()) as { channel?: string; provider?: string };
      if (channel.channel === "chutes" || channel.provider === "chutes") {
        setChannelMode("chutes");
        await bootstrapChutes(activeConfig);
        return;
      }
      await bootstrapMock(activeConfig);
    } catch {
      setLock("failed");
    }
  }

  async function refreshVault(activeConfig: PublicConfig, preferredId = workspaceId) {
    const epoch = vaultEpoch.current;
    try {
      const status = await fetchVaultStatus(activeConfig.vaultUrl);
      if (epoch !== vaultEpoch.current) return;
      setVault(status);
      setVaultReachable(true);
      if (!status.unlocked) {
        setWorkspaces([]);
        setDocuments([]);
        return;
      }
      const nextWorkspaces = await fetchWorkspaces(activeConfig.vaultUrl);
      if (epoch !== vaultEpoch.current) return;
      setWorkspaces(nextWorkspaces);
      const selected = nextWorkspaces.some((item) => item.id === preferredId)
        ? preferredId
        : nextWorkspaces[0]?.id || "general";
      setWorkspaceId(selected);
      setDocuments(await fetchDocuments(activeConfig.vaultUrl, selected));
    } catch (error) {
      if (epoch !== vaultEpoch.current) return;
      if (error instanceof VaultLockedError) {
        setVault((current) => (current ? { ...current, unlocked: false } : current));
        setWorkspaces([]);
        setDocuments([]);
        return;
      }
      setVaultReachable(false);
    }
  }

  useEffect(() => {
    void (async () => {
      const next = await loadConfig();
      setConfig(next);
      setApiKey(next.demoApiKey);
      await bootstrap(next);
      await refreshVault(next);
    })();
  }, []);

  useEffect(() => {
    if (!config) return;
    const timer = window.setInterval(() => {
      void refreshVault(config);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [config, workspaceId]);

  function startNewChat() {
    const conversation = freshConversation();
    setConversations((current) => [conversation, ...current]);
    setActiveId(conversation.id);
    setChatError("");
    setInput("");
  }

  function latestAudit() {
    const items = conversations.find((item) => item.id === activeId)?.items ?? [];
    for (let index = items.length - 1; index >= 0; index -= 1) {
      const item = items[index];
      if (item.role === "assistant" && item.audit) return item.audit;
    }
    return null;
  }

  function openDrawer(audit: Audit | null) {
    setSelectedAudit(audit);
    setDrawerOpen(true);
  }

  async function onCreateWorkspace() {
    if (!config || !vault?.unlocked) {
      setVaultOpen(true);
      return;
    }
    const name = workspaceName.trim();
    if (!name) {
      setCreatingWorkspace(true);
      return;
    }
    setVaultError("");
    try {
      const created = await createWorkspace(config.vaultUrl, name);
      setWorkspaceName("");
      setCreatingWorkspace(false);
      await refreshVault(config, created.id);
    } catch (error) {
      setVaultError(error instanceof Error ? error.message : "The workspace was not created.");
    }
  }

  async function onInit() {
    if (!config) return;
    setVaultBusy(true);
    setVaultError("");
    try {
      const status = await initVault(config.vaultUrl, passphrase);
      setVault(status);
      setPassphrase("");
      setVaultWarning("Vault created. Unlock it to add documents.");
    } catch (error) {
      setVaultError(error instanceof Error ? error.message : "The vault was not created.");
    } finally {
      setVaultBusy(false);
    }
  }

  async function onUnlock() {
    if (!config) return;
    setVaultBusy(true);
    setVaultError("");
    setVaultWarning("");
    try {
      await unlockVault(config.vaultUrl, passphrase);
      setPassphrase("");
      await refreshVault(config);
    } catch (error) {
      setVaultError(error instanceof Error ? error.message : "The vault stayed locked.");
    } finally {
      setVaultBusy(false);
    }
  }

  async function onLock() {
    if (!config) return;
    setVaultBusy(true);
    setVaultError("");
    try {
      const status = await lockVault(config.vaultUrl);
      setVault(status);
      setWorkspaces([]);
      setDocuments([]);
    } catch (error) {
      setVaultError(error instanceof Error ? error.message : "The vault stayed unlocked.");
    } finally {
      setVaultBusy(false);
    }
  }

  async function onUpload(fileList: FileList | null) {
    if (!config || !fileList?.length) return;
    if (!vault?.unlocked) {
      setVaultError("Unlock the vault before uploading.");
      return;
    }
    setVaultBusy(true);
    setVaultError("");
    setVaultWarning("");
    try {
      for (const file of Array.from(fileList)) {
        try {
          await uploadDocument(config.vaultUrl, workspaceId, file);
        } catch (error) {
          const message = error instanceof Error ? error.message : "The file was not indexed.";
          if (error instanceof VaultLockedError) throw error;
          setVaultWarning(message);
        }
      }
      await refreshVault(config, workspaceId);
    } catch (error) {
      setVaultError(error instanceof VaultLockedError ? "The vault is locked." : "The upload did not finish.");
    } finally {
      setVaultBusy(false);
    }
  }

  async function onDelete(documentId: string) {
    if (!config) return;
    setVaultError("");
    try {
      await deleteDocument(config.vaultUrl, documentId);
      await refreshVault(config, workspaceId);
    } catch (error) {
      setVaultError(error instanceof Error ? error.message : "The document was not removed.");
    }
  }

  function appendUser(conversationId: string, trimmed: string) {
    setConversations((current) =>
      current.map((conversation) => {
        if (conversation.id !== conversationId) return conversation;
        const title = conversation.items.some((item) => item.role === "user") ? conversation.title : trimmed.slice(0, 42);
        return {
          ...conversation,
          title,
          items: [...conversation.items, { id: crypto.randomUUID(), role: "user", content: trimmed }],
        };
      }),
    );
  }

  function systemPrompt(chunks: RetrievedChunk[]) {
    return `You are a confidential enterprise assistant. Answer only from the passages below. The browser encrypts the passages and the question before they leave this computer.\n\n${passageBlock(chunks)}`;
  }

  function giveUpOnChutes(attempts: number, attestMs = 0, invokeMs = 0) {
    setChutesTurn({ attempts, servedInstance: "", attestMs, invokeMs });
    setChutesSession(null);
    setChutesView({
      ...chutesFallback,
      detail: "The attested instance was no longer listed when the ciphertext was sent. The demo enclave key was not used.",
      inference: "No model was called, and the demo enclave key was not used.",
    });
    setLock("failed");
    setChatError(
      `The verified instance left before this message could be sent. After ${attempts} attempts, no listed instance stayed available. Nothing was sent to a model, and the demo enclave key was not used.`,
    );
  }

  async function sendChutes(question: string, retrieval: RetrievalResult, conversationId: string) {
    const chunks = retrieval.chunks;
    if (!config) return;
    const innerMessages = [
      { role: "system", content: systemPrompt(chunks) },
      { role: "user", content: question },
    ];
    appendUser(conversationId, question);
    const exclude = new Set<string>();
    const attemptsAllowed = 3;
    let attestMs = 0;
    let invokeMs = 0;
    try {
      for (let attempt = 1; attempt <= attemptsAllowed; attempt += 1) {
        const attestStarted = Date.now();
        const assessed = await attestChutes(config, exclude);
        attestMs += Date.now() - attestStarted;
        const session = assessed.session;
        if (!session) {
          if (attempt === attemptsAllowed) {
            giveUpOnChutes(attempt, attestMs, invokeMs);
            return;
          }
          continue;
        }
        setChutesView(assessed.view);
        setChutesSession(session);
        setLock("verified");
        const inner = { model: session.model, stream: false as const, messages: innerMessages };
        const sealed = await buildE2eeRequest(session.e2ePubkeyB64, inner);
        const ciphertext = bytesToB64(sealed.blob);
        const requestBody = {
          stream: false as const,
          provider: "chutes" as const,
          chuteId: session.chuteId,
          instanceId: session.instanceId,
          ciphertext,
          e2ePath: "/v1/chat/completions",
        };
        const raw = JSON.stringify(requestBody);
        const sensitive = [question, ...chunks.map((chunk) => chunk.text)].filter(Boolean);
        if (sensitive.some((piece) => raw.includes(piece))) throw new Error("aborted");
        const invokeStarted = Date.now();
        const response = await fetch(`${config.routerUrl}/v1/chat/completions`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${apiKey.trim()}`,
            "X-Request-Id": crypto.randomUUID(),
          },
          body: raw,
          signal: AbortSignal.timeout(180000),
        });
        invokeMs += Date.now() - invokeStarted;
        if (response.status === 409) {
          exclude.add(session.instanceId);
          if (attempt === attemptsAllowed) {
            giveUpOnChutes(attempt, attestMs, invokeMs);
            return;
          }
          continue;
        }
        if (response.status === 503) {
          giveUpOnChutes(attempt, attestMs, invokeMs);
          return;
        }
        const data = (await response.json()) as {
          provider?: string;
          instanceId?: string;
          chuteId?: string;
          ciphertext?: string;
          forwardId?: string;
        };
        if (
          !response.ok ||
          data.provider !== "chutes" ||
          data.instanceId !== session.instanceId ||
          data.chuteId !== session.chuteId ||
          typeof data.ciphertext !== "string" ||
          typeof data.forwardId !== "string"
        ) {
          giveUpOnChutes(attempt, attestMs, invokeMs);
          return;
        }
        const opened = await decryptE2eeResponse(b64ToBytes(data.ciphertext), sealed.responseSecretKey);
        const content = e2eeCompletionText(opened);
        const usage = usageCounts(opened);
        const requestSha256 = await sha256Hex(ciphertext);
        const responseSha256 = await sha256Hex(data.ciphertext);
        const record = chutesForwardRecord({
          forwardId: data.forwardId,
          requestSha256,
          responseSha256,
          instanceId: session.instanceId,
          chuteId: session.chuteId,
        });
        type AnchorRecord = { receiptSha256?: string; txHash?: string; mode?: string; note?: string };
        let stored: AnchorRecord | null = null;
        try {
          const anchorRes = await fetch(`${config.routerUrl}/v1/anchors/${data.forwardId}`, {
            headers: { Authorization: `Bearer ${apiKey.trim()}` },
          });
          if (anchorRes.ok) stored = (await anchorRes.json()) as AnchorRecord;
        } catch {
          stored = null;
        }
        const anchorStatus = await compareChutesAnchor(record, stored);
        const audit: Audit = {
          plain: [question, ...chunks.map((chunk) => chunk.text)].join("\n\n"),
          ciphertext,
          txHash: stored?.txHash || response.headers.get("X-Anchor-Tx") || "—",
          anchorNote: stored?.note || "Ciphertext digest only. Not a signature over the plaintext.",
          anchorStatus,
          inferenceLabel: `Chutes · ${session.model} · instance ${session.instanceId} · Intel TDX DCAP UpToDate · NVIDIA GPU passed`,
          provenance: provenanceOf(chunks),
          minCosine: retrieval.minCosine,
          filteredChunks: retrieval.filteredChunks,
          provider: "chutes",
          fallback: false,
          promptTokens: usage.prompt,
          completionTokens: usage.completion,
        };
        setChutesTurn({ attempts: attempt, servedInstance: session.instanceId, attestMs, invokeMs });
        setConversations((current) =>
          current.map((conversation) =>
            conversation.id === conversationId
              ? {
                  ...conversation,
                  items: [
                    ...conversation.items,
                    {
                      id: crypto.randomUUID(),
                      role: "assistant",
                      content: content || "The model returned no text.",
                      receiptOk: true,
                      audit,
                      sources: chunks.map((chunk) => ({ filename: chunk.filename, location: chunk.location })),
                    },
                  ],
                }
              : conversation,
          ),
        );
        return;
      }
      giveUpOnChutes(attemptsAllowed, attestMs, invokeMs);
    } catch {
      setChutesTurn({ attempts: attemptsAllowed, servedInstance: "", attestMs, invokeMs });
      setChatError("This message was not sent. The demo enclave key was not used.");
    }
  }

  async function sendMock(question: string, retrieval: RetrievalResult, conversationId: string) {
    const chunks = retrieval.chunks;
    if (!config || !teePublicKey) return;
    const inner = {
      model: "deepseek-chat",
      messages: [
        { role: "system", content: systemPrompt(chunks) },
        { role: "user", content: question },
      ],
    };
    appendUser(conversationId, question);
    try {
      const ephemeral = await generateEphemeral();
      const sealed = await seal({
        myPrivateKey: ephemeral.privateKey,
        theirPublicRaw: b64ToBytes(teePublicKey),
        payload: inner,
        aadBytes: ephemeral.publicRaw,
        infoLabel: REQUEST_INFO,
      });
      const requestBody = {
        stream: false as const,
        model: "deepseek-chat",
        ephemeralPublicKey: ephemeral.publicB64,
        nonce: sealed.nonce,
        messages: sealed.ciphertext,
      };
      const raw = JSON.stringify(requestBody);
      const sensitive = [question, ...chunks.map((chunk) => chunk.text)].filter(Boolean);
      if (sensitive.some((piece) => raw.includes(piece))) throw new Error("aborted");
      const response = await fetch(`${config.routerUrl}/v1/chat/completions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey.trim()}`,
          "X-Request-Id": crypto.randomUUID(),
        },
        body: raw,
        signal: AbortSignal.timeout(180000),
      });
      const data = (await response.json()) as {
        error?: string;
        nonce?: string;
        ciphertext?: string;
        receipt?: ReceiptEnvelope;
      };
      if (!response.ok || !data.nonce || !data.ciphertext || !data.receipt) {
        setChatError("This message was not sent.");
        return;
      }
      const opened = await openSeal({
        myPrivateKey: ephemeral.privateKey,
        theirPublicRaw: b64ToBytes(teePublicKey),
        nonceB64: data.nonce,
        ciphertextB64: data.ciphertext,
        aadBytes: ephemeral.publicRaw,
        infoLabel: RESPONSE_INFO,
      });
      const promptSha256 = await sha256Hex(payloadBytes(inner));
      const completionSha256 = await sha256Hex(new TextEncoder().encode(opened.content));
      const receipt = await verifyReceipt(data.receipt, pin, { promptSha256, completionSha256 });
      if (!receipt.ok) {
        setConversations((current) =>
          current.map((conversation) =>
            conversation.id === conversationId
              ? { ...conversation, items: [...conversation.items, { id: crypto.randomUUID(), role: "assistant", withheld: true }] }
              : conversation,
          ),
        );
        return;
      }
      type AnchorRecord = { receiptSha256?: string; txHash?: string; mode?: string; note?: string };
      let record: AnchorRecord | null = null;
      try {
        const anchorRes = await fetch(`${config.routerUrl}/v1/anchors/${receipt.body.receiptId}`, {
          headers: { Authorization: `Bearer ${apiKey.trim()}` },
        });
        if (anchorRes.ok) record = (await anchorRes.json()) as AnchorRecord;
      } catch {
        record = null;
      }
      const anchorStatus = await compareAnchor(data.receipt, record);
      const audit: Audit = {
        plain: [question, ...chunks.map((chunk) => chunk.text)].join("\n\n"),
        ciphertext: sealed.ciphertext,
        txHash: record?.txHash || response.headers.get("X-Anchor-Tx") || "—",
        anchorNote:
          record?.note ||
          (record?.mode === "evm"
            ? "Submitted to the configured EVM network. The chain stores only the receipt digest."
            : record?.mode === "simulated-fallback"
              ? "Chain submission failed. Fell back to a simulated local anchor."
              : record?.mode === "simulated"
                ? "simulated local anchor, not broadcast to a chain"
                : "No anchor note yet"),
        anchorStatus,
        inferenceLabel: inferenceLabel(receipt.body),
        provenance: provenanceOf(chunks),
        minCosine: retrieval.minCosine,
        filteredChunks: retrieval.filteredChunks,
        provider: "mock",
        fallback: true,
      };
      setConversations((current) =>
        current.map((conversation) =>
          conversation.id === conversationId
            ? {
                ...conversation,
                items: [
                  ...conversation.items,
                  {
                    id: crypto.randomUUID(),
                    role: "assistant",
                    content: opened.content,
                    receiptOk: true,
                    audit,
                    sources: chunks.map((chunk) => ({ filename: chunk.filename, location: chunk.location })),
                  },
                ],
              }
            : conversation,
        ),
      );
    } catch {
      setChatError("This message was not sent.");
    }
  }

  async function sendQuestion(question: string) {
    if (!config || lock !== "verified" || busy) return;
    const trimmed = question.trim();
    if (!trimmed) return;
    const conversationId = activeId || conversations[0]?.id;
    if (!conversationId) return;
    if (channelMode === "chutes" && !chutesSession) return;
    if (channelMode !== "chutes" && !teePublicKey) return;
    setBusy(true);
    setChatError("");
    setInput("");
    try {
      const retrieval = await retrieveChunks(config.vaultUrl, workspaceId, trimmed, 4);
      if (channelMode === "chutes") await sendChutes(trimmed, retrieval, conversationId);
      else await sendMock(trimmed, retrieval, conversationId);
    } catch (error) {
      if (error instanceof VaultLockedError) {
        setChatError("The vault is locked. Unlock it before asking about documents.");
      } else {
        setChatError("The knowledge base did not answer. Nothing was sent.");
      }
    } finally {
      setBusy(false);
    }
  }

  const badgeClass =
    lock === "verified"
      ? "border-[#d5e4d8] bg-[#f3f7f4] text-[#1d6b45]"
      : lock === "failed"
        ? "border-[#e7c1c1] bg-[#fdf2f2] text-[#8d2d2d]"
        : "border-[#e6e2d8] bg-white text-[#6f6b62]";
  const badgeText =
    lock === "verified" ? "Hardware E2EE Verified" : lock === "failed" ? "Circuit breaker open" : "Checking security environment";
  const shownAudit = selectedAudit;
  const status = shownAudit ? shownAudit.anchorStatus : "none";
  const hardware =
    channelMode === "chutes"
      ? chutesView || chutesFallback
      : {
          fingerprint: report?.hardwareFingerprint || "Not available",
          detail: attestationLabel(report),
          claim: lock === "verified" ? "The encryption public key matches the pinned trust root." : "The encryption public key does not match the trust root. The channel is closed.",
          inference: "—",
          passed: lock === "verified",
        };
  const inferenceText = shownAudit?.inferenceLabel || (channelMode === "chutes" ? hardware.inference : "—");
  const vaultLabel = !vaultReachable ? "Vault unreachable" : vault?.unlocked ? "Vault Unlocked" : "Vault Locked";
  const docCount = vault?.documentCount ?? 0;

  return (
    <div className="flex h-screen flex-col bg-[#f7f6f3] text-[#1f1e1b] md:flex-row">
      <aside className="flex w-full shrink-0 flex-col border-b border-[#eceae4] bg-[#fbfbfa] px-3 py-3 md:h-full md:w-[232px] md:min-h-0 md:overflow-hidden md:border-b-0 md:border-r md:py-4">
        <button
          type="button"
          data-testid="new-chat"
          className="flex h-10 w-full items-center justify-center rounded-lg border border-[#e4e1d8] bg-white text-sm hover:bg-[#f7f6f3]"
          onClick={startNewChat}
        >
          + New Private Chat
        </button>
        <div className="mt-3">
          <label className="px-1 text-[11px] uppercase tracking-wide text-[#8a867c]" htmlFor="workspace-select">
            Workspace
          </label>
          <div className="mt-1 flex gap-1">
            <select
              id="workspace-select"
              data-testid="workspace-select"
              aria-label="Workspace"
              className="h-9 min-w-0 flex-1 rounded-lg border border-[#e4e1d8] bg-white px-2 text-sm"
              value={shownWorkspaces.some((item) => item.id === workspaceId) ? workspaceId : shownWorkspaces[0]?.id}
              disabled={!vault?.unlocked}
              onChange={(event) => {
                vaultEpoch.current += 1;
                const next = event.target.value;
                setWorkspaceId(next);
                if (config && vault?.unlocked) void fetchDocuments(config.vaultUrl, next).then(setDocuments).catch(() => setDocuments([]));
              }}
            >
              {shownWorkspaces.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              data-testid="workspace-new"
              className="h-9 shrink-0 rounded-lg border border-[#e4e1d8] bg-white px-2 text-xs"
              onClick={() => {
                if (!vault?.unlocked) {
                  setVaultOpen(true);
                  return;
                }
                setCreatingWorkspace(true);
              }}
            >
              + New
            </button>
          </div>
          {creatingWorkspace ? (
            <form
              className="mt-1 flex gap-1"
              onSubmit={(event) => {
                event.preventDefault();
                void onCreateWorkspace();
              }}
            >
              <input
                data-testid="workspace-name"
                aria-label="New workspace name"
                className="h-8 min-w-0 flex-1 rounded-lg border border-[#e4e1d8] px-2 text-xs"
                value={workspaceName}
                placeholder="Workspace name"
                onChange={(event) => setWorkspaceName(event.target.value)}
              />
              <button type="submit" className="h-8 rounded-lg bg-[#1f1e1b] px-2 text-xs text-white">
                Add
              </button>
            </form>
          ) : null}
        </div>
        <button
          type="button"
          data-testid="vault-status"
          data-state={vault?.unlocked ? "unlocked" : "locked"}
          className="mt-3 rounded-lg border border-[#e4e1d8] bg-white px-2.5 py-2 text-left hover:bg-[#f7f6f3]"
          onClick={() => {
            setVaultError("");
            setVaultOpen(true);
          }}
        >
          <span className="block text-sm">{vaultLabel}</span>
          <span className="block text-xs text-[#6f6b62]">{docCount} documents · Manage docs</span>
        </button>
        <ul data-testid="conversation-list" className="mt-3 max-h-28 space-y-1 overflow-auto md:max-h-none md:flex-1">
          {conversations.map((conversation) => (
            <li key={conversation.id}>
              <button
                type="button"
                data-testid="conversation-item"
                aria-current={conversation.id === active?.id ? "page" : undefined}
                className={`w-full truncate rounded-lg px-2.5 py-2 text-left text-sm ${
                  conversation.id === active?.id ? "bg-[#f3efe6] text-[#1f1e1b]" : "text-[#5c5952] hover:bg-[#f3f1eb]"
                }`}
                onClick={() => {
                  setActiveId(conversation.id);
                  setChatError("");
                }}
              >
                {conversation.title}
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <main className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex h-16 shrink-0 items-center justify-end px-4 sm:px-6">
          <button
            type="button"
            data-testid="security-badge"
            data-channel={channelMode}
            data-state={lock}
            className={`max-w-full rounded-full border px-3.5 py-1.5 text-left text-sm ${badgeClass}`}
            onClick={() => openDrawer(latestAudit())}
          >
            {badgeText}
          </button>
        </header>

        <section aria-label="Conversation" className="flex min-h-0 flex-1 flex-col overflow-auto">
          {active && active.items.length === 0 ? (
            <div className="mx-auto flex w-full max-w-[760px] flex-1 flex-col justify-center px-6 pb-8">
              <h1 className="text-[28px] font-medium tracking-tight">What should we look up?</h1>
              <p className="mt-2 text-sm text-[#6f6b62]">Pick a workspace, or ask directly. Documents stay in the encrypted vault on this machine.</p>
              <div className="mt-8 grid gap-3 sm:grid-cols-3">
                {SCENARIOS.map((scenario) => (
                  <button
                    key={scenario.id}
                    type="button"
                    data-testid={scenario.id}
                    aria-label={scenario.title}
                    disabled={lock !== "verified" || busy}
                    className="rounded-2xl border border-[#eceae4] bg-white px-4 py-4 text-left hover:border-[#ddd8cc] disabled:cursor-not-allowed disabled:opacity-50"
                    onClick={() => void sendQuestion(scenario.prompt)}
                  >
                    <span className="block text-[15px]">{scenario.title}</span>
                    <span className="mt-1 block text-xs leading-5 text-[#6f6b62]">{scenario.detail}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <div className="mx-auto flex w-full max-w-[720px] flex-1 flex-col gap-6 px-6 py-4">
              {active?.items.map((item) =>
                item.role === "user" ? (
                  <div key={item.id} className="flex justify-end">
                    <p data-testid="user-message" className="max-w-[80%] whitespace-pre-wrap rounded-2xl bg-[#f3efe6] px-4 py-3 text-[15px] leading-7">
                      {item.content}
                    </p>
                  </div>
                ) : (
                  <div key={item.id} data-testid="assistant-message" className="max-w-[640px]">
                    {item.withheld ? (
                      <p data-testid="answer-withheld" className="text-[15px] leading-7 text-[#8d2d2d]">
                        This answer failed verification and is not shown.
                      </p>
                    ) : (
                      <p data-testid="assistant-text" className="whitespace-pre-wrap text-[15px] leading-7">
                        {item.content}
                      </p>
                    )}
                    {item.sources?.length ? (
                      <div className="mt-2 flex flex-wrap gap-2">
                        {item.sources.map((source) => (
                          <button
                            key={`${source.filename}-${source.location}`}
                            type="button"
                            data-testid="source-tag"
                            className="text-xs text-[#6f6b62] underline decoration-[#d9d4c8] underline-offset-2 hover:text-[#1f1e1b]"
                            onClick={() => openDrawer(item.audit ?? null)}
                          >
                            {source.filename} · {source.location}
                          </button>
                        ))}
                      </div>
                    ) : null}
                    {item.receiptOk ? (
                      <button
                        type="button"
                        data-testid="receipt-mark"
                        data-state="verified"
                        className="mt-2 block text-xs text-[#8a867c] hover:text-[#1f1e1b]"
                        onClick={() => openDrawer(item.audit ?? null)}
                      >
                        [Verified E2EE]
                      </button>
                    ) : null}
                  </div>
                ),
              )}
            </div>
          )}
        </section>

        <form
          className="shrink-0 px-4 pb-5 sm:px-6"
          onSubmit={(event) => {
            event.preventDefault();
            void sendQuestion(input);
          }}
        >
          <div className="mx-auto max-w-[720px] rounded-2xl border border-[#e6e2d8] bg-white px-4 py-3">
            {chutesTurn ? (
              <p
                data-testid="chutes-turn"
                data-attempts={chutesTurn.attempts}
                data-served-instance={chutesTurn.servedInstance}
                data-attest-ms={chutesTurn.attestMs}
                data-invoke-ms={chutesTurn.invokeMs}
                className="sr-only"
              >
                {chutesTurn.servedInstance
                  ? `Served by ${chutesTurn.servedInstance} after ${chutesTurn.attempts} attempts`
                  : `Stopped after ${chutesTurn.attempts} attempts`}
              </p>
            ) : null}
            {chatError ? (
              <p data-testid="chat-error" className="mb-2 text-sm text-[#8d2d2d]">
                {chatError}
              </p>
            ) : null}
            <Textarea
              data-testid="chat-input"
              aria-label="Question"
              placeholder={lock === "verified" ? "Ask a question. It is encrypted on this computer before it is sent." : "The security environment is not ready. Sending is paused."}
              disabled={lock !== "verified"}
              value={input}
              className="min-h-[52px] resize-none border-0 bg-transparent px-0 py-1 shadow-none focus:border-transparent"
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void sendQuestion(input);
                }
              }}
            />
            <div className="mt-1 flex justify-end">
              <Button
                data-testid="send-button"
                aria-label="Send"
                type="submit"
                disabled={lock !== "verified" || busy || !input.trim()}
                className="disabled:bg-[#eceae4] disabled:text-[#8a867c] disabled:opacity-100"
              >
                {busy ? "Sending" : "Send"}
              </Button>
            </div>
          </div>
        </form>
      </main>

      <Dialog open={vaultOpen} onOpenChange={setVaultOpen}>
        <DialogContent data-testid="vault-modal">
          <DialogTitle>Knowledge vault</DialogTitle>
          <DialogDescription>Documents are encrypted at rest. The vault holds no key until you unlock it.</DialogDescription>
          <p className="mt-3 text-sm text-[#3f3d38]" data-testid="vault-modal-status">
            {vaultLabel}. {docCount} documents.
          </p>
          {vaultError ? (
            <p data-testid="vault-error" className="mt-2 text-sm text-[#8d2d2d]">
              {vaultError}
            </p>
          ) : null}
          {vaultWarning ? (
            <p data-testid="vault-warning" className="mt-2 text-sm text-[#6f4b16]">
              {vaultWarning}
            </p>
          ) : null}
          {!vault?.unlocked ? (
            <div className="mt-4 space-y-3">
              <input
                data-testid="vault-passphrase"
                aria-label="Master passphrase"
                type="password"
                autoComplete="off"
                className="h-10 w-full rounded-lg border border-[#e4e1d8] px-3 text-sm"
                placeholder="Master passphrase"
                value={passphrase}
                onChange={(event) => setPassphrase(event.target.value)}
              />
              <div className="flex gap-2">
                {!vault?.initialized ? (
                  <Button data-testid="vault-init" type="button" disabled={vaultBusy || passphrase.length < 8} onClick={() => void onInit()}>
                    Create vault
                  </Button>
                ) : (
                  <Button data-testid="vault-unlock" type="button" disabled={vaultBusy || passphrase.length < 8} onClick={() => void onUnlock()}>
                    Unlock
                  </Button>
                )}
              </div>
            </div>
          ) : (
            <div className="mt-4 space-y-4">
              <div className="flex items-center justify-between gap-3">
                <p className="text-sm text-[#3f3d38]">
                  Workspace: {shownWorkspaces.find((item) => item.id === workspaceId)?.name || workspaceId}
                </p>
                <Button data-testid="vault-lock" type="button" variant="outline" disabled={vaultBusy} onClick={() => void onLock()}>
                  Lock vault
                </Button>
              </div>
              <label className="flex h-10 cursor-pointer items-center justify-center rounded-lg border border-dashed border-[#d9d4c8] text-sm">
                <input
                  data-testid="vault-upload"
                  aria-label="Upload a document"
                  className="sr-only"
                  type="file"
                  multiple
                  accept=".pdf,.docx,.xlsx,.csv,.txt,.md,application/pdf,text/plain"
                  onChange={(event) => {
                    void onUpload(event.target.files);
                    event.target.value = "";
                  }}
                />
                Upload PDF, DOCX, XLSX, or TXT
              </label>
              {documents.length === 0 ? (
                <p data-testid="vault-empty" className="text-sm text-[#8a867c]">
                  No documents in this workspace.
                </p>
              ) : (
                <ul className="space-y-2">
                  {documents.map((doc) => (
                    <li key={doc.id} data-testid="vault-doc" className="flex items-center justify-between gap-3 text-sm">
                      <span className="min-w-0 truncate">
                        {doc.filename}
                        <span className="ml-2 text-xs text-[#6f6b62]">{doc.chunkCount} chunks</span>
                      </span>
                      <button type="button" data-testid="vault-delete" className="text-xs text-[#8a867c]" onClick={() => void onDelete(doc.id)}>
                        Delete
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="mt-6">
            <DialogClose asChild>
              <Button variant="outline" type="button" aria-label="Close vault">
                Close
              </Button>
            </DialogClose>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={drawerOpen} onOpenChange={setDrawerOpen}>
        <DrawerContent data-testid="auditor-drawer">
          <DialogTitle>Security & Audit</DialogTitle>
          <DialogDescription>Plaintext stays on this computer. The router forwards ciphertext only.</DialogDescription>
          <div className="mt-6 space-y-5 text-sm leading-6">
            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">Plaintext and ciphertext</h2>
              <div className="mt-2 grid gap-3">
                <div>
                  <p className="text-xs text-[#8a867c]">Before encryption</p>
                  <p data-testid="plaintext-compare" className="mt-1 whitespace-pre-wrap rounded-xl bg-[#f7f6f3] px-3 py-3 text-[13px] leading-6">
                    {shownAudit?.plain || "No encrypted question has been sent yet."}
                  </p>
                </div>
                <div>
                  <p className="text-xs text-[#8a867c]">What left this computer</p>
                  <p data-testid="ciphertext-compare" className="mt-1 break-all rounded-xl bg-[#f7f6f3] px-3 py-3 font-mono text-[12px] leading-5 text-[#3f3d38]">
                    {shownAudit ? `${shownAudit.ciphertext.slice(0, 96)}… ${shownAudit.ciphertext.length} characters` : "—"}
                  </p>
                </div>
              </div>
            </section>
            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">Hardware fingerprint</h2>
              <p data-testid="hardware-fingerprint" className="mt-2 break-all font-mono text-[12px] leading-5">
                {hardware.fingerprint}
              </p>
              <p data-testid="hardware-detail" className="mt-2 whitespace-pre-wrap text-[13px] leading-6 text-[#3f3d38]">
                {hardware.detail}
              </p>
              <p data-testid="attestation-claim" className="text-[13px] text-[#3f3d38]">
                {hardware.claim}
              </p>
              {channelMode === "chutes" ? (
                <p data-testid="accepted-instance" className="mt-2 break-all font-mono text-[12px] leading-5">
                  {chutesSession?.instanceId || "No accepted instance"}
                </p>
              ) : null}
            </section>
            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">Retrieved chunk provenance</h2>
              {shownAudit ? (
                <p data-testid="retrieval-filter" className="mt-2 text-[13px] text-[#3f3d38]">
                  Minimum cosine {shownAudit.minCosine}. Filtered chunks {shownAudit.filteredChunks}.
                </p>
              ) : null}
              {shownAudit?.provenance.length ? (
                <>
                  <p data-testid="retrieval-mode" className="mt-2 text-[13px] text-[#3f3d38]">
                    Retrieval Mode {retrievalModeLabel(shownAudit.provenance[0]?.retrieval_mode)}
                  </p>
                  <ul data-testid="chunk-provenance" className="mt-2 space-y-2">
                    {shownAudit.provenance.map((row) => (
                      <li key={row.chunk_sha256} data-testid="chunk-provenance-row" className="rounded-xl bg-[#f7f6f3] px-3 py-2 text-[12px] leading-5">
                        <p>
                          {row.filename} · {row.location}
                        </p>
                        <p data-testid="chunk-sha" className="break-all font-mono text-[#3f3d38]">
                          {row.chunk_sha256}
                        </p>
                        <p data-testid="bm25-score">
                          bm25 {row.bm25_score} · semantic {row.semantic_score} · fused {row.score}
                        </p>
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <p data-testid="chunk-provenance" className="mt-2 text-[13px] text-[#6f6b62]">
                  No passages were retrieved for this turn.
                </p>
              )}
            </section>
            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">Receipt anchor</h2>
              <p data-testid="anchor-tx" className="mt-2 break-all font-mono text-[12px] leading-5">
                {shownAudit?.txHash || "—"}
              </p>
              <p
                data-testid="anchor-status"
                className={`mt-1 text-[13px] ${status === "verified" ? "text-[#1d6b45]" : status === "mismatch" ? "text-[#8d2d2d]" : "text-[#6f6b62]"}`}
              >
                {anchorStatusText(status)}
              </p>
              <p data-testid="anchor-mode" className="text-[13px] text-[#6f6b62]">
                {shownAudit?.anchorNote || "No anchor yet"}
              </p>
            </section>
            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">Inference source</h2>
              <p
                data-testid="inference-source"
                data-provider={shownAudit?.provider || (channelMode === "chutes" ? "chutes" : "mock")}
                data-fallback={shownAudit ? (shownAudit.fallback ? "true" : "false") : "true"}
                data-prompt-tokens={shownAudit?.promptTokens ?? ""}
                data-completion-tokens={shownAudit?.completionTokens ?? ""}
                className="mt-1 text-[13px]"
              >
                {inferenceText}
              </p>
            </section>
          </div>
          <div className="mt-6">
            <DialogClose asChild>
              <Button variant="outline" aria-label="Close">
                Close
              </Button>
            </DialogClose>
          </div>
        </DrawerContent>
      </Dialog>
    </div>
  );
}
