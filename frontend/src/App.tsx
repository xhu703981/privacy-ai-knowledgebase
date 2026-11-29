import { useEffect, useMemo, useState } from "react";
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
import { chunkText, retrieve } from "@rag";
import { loadConfig, type PublicConfig } from "./lib/config";
import { extractPdfText } from "./lib/pdf";
import { Button } from "./components/ui/button";
import { Textarea } from "./components/ui/textarea";
import { Dialog, DialogClose, DialogDescription, DialogTitle, DrawerContent } from "./components/ui/dialog";

/**
 * 给企业负责人看的安全对话。
 * 问题和检索片段仍在离开页面前混合加密。密码学细节只在核对抽屉里。
 */

type LockState = "verifying" | "verified" | "failed";

type Doc = {
  name: string;
  chunks: KnowledgeChunk[];
};

type Audit = {
  plain: string;
  ciphertext: string;
  txHash: string;
  anchorNote: string;
  anchorStatus: "verified" | "mismatch" | "missing";
  inferenceLabel: string;
};

type UserItem = { id: string; role: "user"; content: string };
type AssistantItem = {
  id: string;
  role: "assistant";
  content?: string;
  withheld?: boolean;
  receiptOk?: boolean;
  audit?: Audit;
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
    title: "合同风险排查",
    detail: "指出付款、违约和保密条款里需要法务看的地方",
    prompt: "请根据已上传的合同，指出需要法务复核的付款、违约和保密条款。",
  },
  {
    id: "scenario-finance",
    title: "财务制度问答",
    detail: "按公司制度回答报销、审批和额度",
    prompt: "差旅报销的特殊代号和审批人分别是什么？",
  },
  {
    id: "scenario-bid",
    title: "标书初稿生成",
    detail: "依据已有材料整理一页响应要点",
    prompt: "请依据已上传材料，起草一页标书响应要点，先列范围再列承诺。",
  },
];

function freshConversation(): Conversation {
  return { id: crypto.randomUUID(), title: "新的安全对话", items: [] };
}

function inferenceLabel(body: ReceiptBody) {
  if (body.calledUpstream === true && body.inferenceMode === "phala-redpill") return "已调用 Phala RedPill";
  if (body.calledUpstream === true && body.inferenceMode === "near-ai") return "已调用 NEAR AI Cloud";
  if (body.calledUpstream === true) return "已调用外部模型";
  if (body.attempted) return "外部模型未接通，已回退演示存根";
  return "演示存根，未调用外部模型";
}

function attestationLabel(report: AttestationReport | null) {
  const remote = report?.remoteAttestation as RemoteAttestation | undefined;
  if (!remote || remote.status === "not-configured") {
    return "mock-v1 演示证明。这次没有向 Phala 或 NEAR 索取远程报告。";
  }
  if (remote.status === "fetched") {
    const digest = remote.digest ? `，摘要 ${remote.digest.slice(0, 18)}` : "";
    return `已取回 ${remote.source || "远程"} 证明（${remote.teeType || "remote"}${digest}）。加密通道仍使用演示飞地密钥，没有把远程报告当成验签根。`;
  }
  return "远程证明没有取到，已回退 mock-v1。加密通道仍使用演示飞地密钥。";
}

function anchorStatusText(status: Audit["anchorStatus"] | "none") {
  if (status === "verified") return "校验通过";
  if (status === "mismatch") return "校验不一致";
  if (status === "missing") return "未找到锚定记录";
  return "尚无锚定记录";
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
  const [docs, setDocs] = useState<Doc[]>([]);
  const [kbError, setKbError] = useState("");
  const [conversations, setConversations] = useState<Conversation[]>(() => [freshConversation()]);
  const [activeId, setActiveId] = useState(() => "");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [chatError, setChatError] = useState("");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedAudit, setSelectedAudit] = useState<Audit | null>(null);

  const chunks = useMemo(() => docs.flatMap((doc) => doc.chunks), [docs]);
  const active = conversations.find((item) => item.id === activeId) ?? conversations[0];

  useEffect(() => {
    setActiveId((current) => current || conversations[0]?.id || "");
  }, [conversations]);

  const chutesFallback: ChutesView = {
    fingerprint: "尚未建立。当前是 Chutes 模式，没有改用演示飞地密钥。",
    detail: "证明没有完成。",
    claim: "密码学证明未通过。形状正确的证据不是 DCAP 通过。",
    inference: "Chutes 模式已打开，Intel TDX 与 NVIDIA 证明没有完成，没有调用模型。",
    passed: false,
  };

  async function bootstrapMock(activeConfig: PublicConfig) {
    const response = await fetch(`${activeConfig.teeUrl}/v1/attestation`, { cache: "no-store" });
    if (!response.ok) throw new Error("证明节点没有响应");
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

  async function bootstrapChutes(activeConfig: PublicConfig) {
    const nonce = [...crypto.getRandomValues(new Uint8Array(32))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
    const response = await fetch(`${activeConfig.teeUrl}/v1/chutes/verify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      cache: "no-store",
      body: JSON.stringify({ attestationNonce: nonce }),
    });
    const body = (await response.json()) as ChutesVerifyWire;
    const assessed = await assessChutesVerify(nonce, body);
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
      if (!channelRes.ok) throw new Error("通道没有响应");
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

  useEffect(() => {
    void (async () => {
      const next = await loadConfig();
      setConfig(next);
      setApiKey(next.demoApiKey);
      await bootstrap(next);
    })();
  }, []);

  async function onFiles(fileList: FileList | null) {
    if (!fileList?.length) return;
    setKbError("");
    const nextDocs: Doc[] = [];
    for (const file of Array.from(fileList)) {
      try {
        const lower = file.name.toLowerCase();
        const isPdf = lower.endsWith(".pdf") || file.type === "application/pdf";
        const isTxt = lower.endsWith(".txt") || file.type.startsWith("text/");
        if (!isPdf && !isTxt) {
          setKbError(`${file.name} 不是 TXT 或 PDF。`);
          continue;
        }
        const text = isPdf ? await extractPdfText(await file.arrayBuffer()) : await file.text();
        const parts = chunkText(text, file.name);
        if (parts.length === 0) {
          setKbError(`${file.name} 没有读出文字。`);
          continue;
        }
        nextDocs.push({ name: file.name, chunks: parts });
      } catch {
        setKbError(`${file.name} 没有读出来。`);
      }
    }
    if (nextDocs.length) {
      setDocs((current) => {
        const names = new Set(nextDocs.map((doc) => doc.name));
        return [...current.filter((doc) => !names.has(doc.name)), ...nextDocs];
      });
    }
  }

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

  async function sendChutes(question: string) {
    if (!config || !chutesSession || lock !== "verified" || busy) return;
    const trimmed = question.trim();
    if (!trimmed) return;
    const conversationId = activeId || conversations[0]?.id;
    if (!conversationId) return;
    const session = chutesSession;
    setBusy(true);
    setChatError("");
    setInput("");

    const snippets = retrieve(trimmed, chunks, 1);
    const snippetBlock = snippets.length
      ? snippets
          .map(
            (snippet, index) =>
              `【片段${index + 1}｜${snippet.source}｜相关度 ${snippet.score.toFixed(2)}】\n${snippet.text}`,
          )
          .join("\n\n")
      : "（本次没有检索到私有片段）";
    const inner = {
      model: session.model,
      stream: false as const,
      messages: [
        {
          role: "system",
          content: `你是企业机密助手。只能依据下面由浏览器本地检索出的私有片段回答。这些片段会和问题一起加密后才离开浏览器。\n\n${snippetBlock}`,
        },
        { role: "user", content: trimmed },
      ],
    };
    setConversations((current) =>
      current.map((conversation) => {
        if (conversation.id !== conversationId) return conversation;
        const title = conversation.items.some((item) => item.role === "user") ? conversation.title : trimmed.slice(0, 18);
        return {
          ...conversation,
          title,
          items: [...conversation.items, { id: crypto.randomUUID(), role: "user", content: trimmed }],
        };
      }),
    );

    try {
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
      const sensitive = [trimmed, ...snippets.map((snippet) => snippet.text)].filter(Boolean);
      if (sensitive.some((piece) => raw.includes(piece))) throw new Error("发送已中止。");

      const response = await fetch(`${config.routerUrl}/v1/chat/completions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey.trim()}`,
          "X-Request-Id": crypto.randomUUID(),
        },
        body: raw,
      });
      if (response.status === 409 || response.status === 503) {
        setChutesSession(null);
        setChutesView({
          ...chutesFallback,
          detail: "这次转发时实例已经不在可验证列表里，或 8641 没有密钥。没有改用演示飞地密钥。",
          inference: "Chutes 实例已失效，没有调用模型，也没有改用演示飞地密钥。",
        });
        setLock("failed");
        setChatError("这次没有发送成功。请稍后重试。");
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
        setChatError("这次没有发送成功。请稍后重试。");
        return;
      }
      const opened = await decryptE2eeResponse(b64ToBytes(data.ciphertext), sealed.responseSecretKey);
      const content = e2eeCompletionText(opened);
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
        plain: [trimmed, ...snippets.map((snippet) => snippet.text)].join("\n\n"),
        ciphertext,
        txHash: stored?.txHash || response.headers.get("X-Anchor-Tx") || "—",
        anchorNote: stored?.note || "只锚定密文摘要，不是对明文的签名回执",
        anchorStatus,
        inferenceLabel: `Chutes · ${session.model} · 实例 ${session.instanceId} · Intel TDX DCAP UpToDate · NVIDIA GPU 已通过`,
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
                    content: content || "模型没有返回文字。",
                    receiptOk: true,
                    audit,
                  },
                ],
              }
            : conversation,
        ),
      );
    } catch {
      setChatError("这次没有发送成功。请稍后重试。");
    } finally {
      setBusy(false);
    }
  }

  async function sendQuestion(question: string) {
    if (!config || lock !== "verified" || busy) return;
    if (channelMode === "chutes") {
      await sendChutes(question);
      return;
    }
    if (!teePublicKey) return;
    const trimmed = question.trim();
    if (!trimmed) return;
    const conversationId = activeId || conversations[0]?.id;
    if (!conversationId) return;
    setBusy(true);
    setChatError("");
    setInput("");

    const snippets = retrieve(trimmed, chunks, 1);
    const snippetBlock = snippets.length
      ? snippets
          .map(
            (snippet, index) =>
              `【片段${index + 1}｜${snippet.source}｜相关度 ${snippet.score.toFixed(2)}】\n${snippet.text}`,
          )
          .join("\n\n")
      : "（本次没有检索到私有片段）";
    const inner = {
      model: "deepseek-chat",
      messages: [
        {
          role: "system",
          content: `你是企业机密助手。只能依据下面由浏览器本地检索出的私有片段回答。这些片段会和问题一起加密后才离开浏览器。\n\n${snippetBlock}`,
        },
        { role: "user", content: trimmed },
      ],
    };

    setConversations((current) =>
      current.map((conversation) => {
        if (conversation.id !== conversationId) return conversation;
        const title = conversation.items.some((item) => item.role === "user") ? conversation.title : trimmed.slice(0, 18);
        return {
          ...conversation,
          title,
          items: [...conversation.items, { id: crypto.randomUUID(), role: "user", content: trimmed }],
        };
      }),
    );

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
      const sensitive = [trimmed, ...snippets.map((snippet) => snippet.text)].filter(Boolean);
      if (sensitive.some((piece) => raw.includes(piece))) {
        throw new Error("发送已中止。");
      }

      const response = await fetch(`${config.routerUrl}/v1/chat/completions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey.trim()}`,
          "X-Request-Id": crypto.randomUUID(),
        },
        body: raw,
      });
      const data = (await response.json()) as {
        error?: string;
        message?: string;
        nonce?: string;
        ciphertext?: string;
        receipt?: ReceiptEnvelope;
      };
      if (!response.ok || !data.nonce || !data.ciphertext || !data.receipt) {
        setChatError("这次没有发送成功。请稍后重试。");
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
              ? {
                  ...conversation,
                  items: [
                    ...conversation.items,
                    { id: crypto.randomUUID(), role: "assistant", withheld: true },
                  ],
                }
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
        plain: [trimmed, ...snippets.map((snippet) => snippet.text)].join("\n\n"),
        ciphertext: sealed.ciphertext,
        txHash: record?.txHash || response.headers.get("X-Anchor-Tx") || "—",
        anchorNote:
          record?.note ||
          (record?.mode === "evm"
            ? "已提交到配置的 EVM 网络，链上数据只有回执摘要"
            : record?.mode === "simulated-fallback"
              ? "链上提交失败，已回退本地模拟锚定"
              : record?.mode === "simulated"
                ? "本地模拟锚定，未广播上链"
                : "尚无锚定说明"),
        anchorStatus,
        inferenceLabel: inferenceLabel(receipt.body),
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
                  },
                ],
              }
            : conversation,
        ),
      );
    } catch {
      setChatError("这次没有发送成功。请稍后重试。");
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
    lock === "verified"
      ? "🛡️ 硬件级端到端加密已开启（零留存）"
      : lock === "failed"
        ? "⚠️ 安全环境异常·已熔断"
        : "正在确认安全环境";
  const shownAudit = selectedAudit;
  const status = shownAudit ? shownAudit.anchorStatus : "none";
  const hardware =
    channelMode === "chutes"
      ? chutesView || chutesFallback
      : {
          fingerprint: report?.hardwareFingerprint || "尚无",
          detail: attestationLabel(report),
          claim: lock === "verified" ? "加密公钥已核对，与出厂信任根一致。" : "加密公钥与信任根不一致，通道已关闭。",
          inference: "—",
          passed: lock === "verified",
        };
  const inferenceText = shownAudit?.inferenceLabel || (channelMode === "chutes" ? hardware.inference : "—");

  return (
    <div className="flex h-screen flex-col bg-[#f7f6f3] text-[#1f1e1b] md:flex-row">
      <aside className="flex w-full shrink-0 flex-col border-b border-[#eceae4] bg-[#fbfbfa] px-3 py-3 md:h-full md:w-[208px] md:min-h-0 md:overflow-hidden md:border-b-0 md:border-r md:py-4">
        <button
          type="button"
          data-testid="new-chat"
          className="flex h-10 w-full items-center justify-center rounded-lg border border-[#e4e1d8] bg-white text-sm hover:bg-[#f7f6f3]"
          onClick={startNewChat}
        >
          + 新建安全对话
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
        <div className="mt-3 md:mt-auto">
          <label className="flex h-10 cursor-pointer items-center justify-center rounded-lg text-sm text-[#3f3d38] hover:bg-[#f3f1eb]">
            <input
              data-testid="file-input"
              aria-label="上传知识文件"
              className="sr-only"
              style={{
                position: "absolute",
                width: 1,
                height: 1,
                padding: 0,
                margin: -1,
                overflow: "hidden",
                clip: "rect(0,0,0,0)",
                whiteSpace: "nowrap",
                border: 0,
              }}
              type="file"
              accept=".txt,.pdf,text/plain,application/pdf"
              multiple
              onChange={(event) => {
                void onFiles(event.target.files);
                event.target.value = "";
              }}
            />
            企业知识库文档上传
          </label>
          {kbError ? (
            <p data-testid="kb-error" className="px-2 text-xs leading-5 text-[#8d2d2d]">
              {kbError}
            </p>
          ) : null}
          {docs.length === 0 ? (
            <p data-testid="kb-empty" className="px-2 text-center text-xs text-[#8a867c]">
              尚未上传
            </p>
          ) : (
            <ul className="mt-1 space-y-1">
              {docs.map((doc) => (
                <li key={doc.name} data-testid="kb-file" className="flex items-center justify-between gap-2 px-2 text-xs text-[#5c5952]">
                  <span className="truncate">{doc.name}</span>
                  <button
                    type="button"
                    className="shrink-0 text-[#8a867c]"
                    aria-label={`移除 ${doc.name}`}
                    onClick={() => setDocs((current) => current.filter((item) => item.name !== doc.name))}
                  >
                    移除
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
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

        <section aria-label="对话" className="flex min-h-0 flex-1 flex-col overflow-auto">
          {active && active.items.length === 0 ? (
            <div className="mx-auto flex w-full max-w-[760px] flex-1 flex-col justify-center px-6 pb-8">
              <h1 className="text-[28px] font-medium tracking-tight">今天想处理哪件事</h1>
              <p className="mt-2 text-sm text-[#6f6b62]">选一个场景，或直接在下面输入。文件只留在这台电脑上。</p>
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
                        这条回答没有通过验签，已不展示。
                      </p>
                    ) : (
                      <p data-testid="assistant-text" className="whitespace-pre-wrap text-[15px] leading-7">
                        {item.content}
                      </p>
                    )}
                    {item.receiptOk ? (
                      <button
                        type="button"
                        data-testid="receipt-mark"
                        data-state="verified"
                        className="mt-2 text-xs text-[#8a867c] hover:text-[#1f1e1b]"
                        onClick={() => openDrawer(item.audit ?? null)}
                      >
                        [已通过防窃听验签]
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
            {chatError ? (
              <p data-testid="chat-error" className="mb-2 text-sm text-[#8d2d2d]">
                {chatError}
              </p>
            ) : null}
            <Textarea
              data-testid="chat-input"
              aria-label="问题"
              placeholder={lock === "verified" ? "输入问题，发送前会在这台电脑上加密" : "安全环境未就绪，已暂停发送"}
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
                aria-label="发送"
                type="submit"
                disabled={lock !== "verified" || busy || !input.trim()}
                className="disabled:bg-[#eceae4] disabled:text-[#8a867c] disabled:opacity-100"
              >
                {busy ? "发送中" : "发送"}
              </Button>
            </div>
          </div>
        </form>
      </main>

      <Dialog open={drawerOpen} onOpenChange={setDrawerOpen}>
        <DrawerContent data-testid="auditor-drawer">
          <DialogTitle>安全核对</DialogTitle>
          <DialogDescription>给信息部门看的核对页。业务对话里只保留回答。</DialogDescription>

          <div className="mt-6 space-y-5 text-sm leading-6">
            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">明文与密文</h2>
              <div className="mt-2 grid gap-3">
                <div>
                  <p className="text-xs text-[#8a867c]">加密前</p>
                  <p data-testid="plaintext-compare" className="mt-1 whitespace-pre-wrap rounded-xl bg-[#f7f6f3] px-3 py-3 text-[13px] leading-6">
                    {shownAudit?.plain || "还没有发送过加密问题。"}
                  </p>
                </div>
                <div>
                  <p className="text-xs text-[#8a867c]">离开这台电脑的内容</p>
                  <p data-testid="ciphertext-compare" className="mt-1 break-all rounded-xl bg-[#f7f6f3] px-3 py-3 font-mono text-[12px] leading-5 text-[#3f3d38]">
                    {shownAudit
                      ? `${shownAudit.ciphertext.slice(0, 96)}… 共 ${shownAudit.ciphertext.length} 个字符`
                      : "—"}
                  </p>
                </div>
              </div>
            </section>

            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">硬件指纹</h2>
              <p data-testid="hardware-fingerprint" className="mt-2 break-all font-mono text-[12px] leading-5">
                {hardware.fingerprint}
              </p>
              <p data-testid="hardware-detail" className="mt-2 whitespace-pre-wrap text-[13px] leading-6 text-[#3f3d38]">
                {hardware.detail}
              </p>
              <p data-testid="attestation-claim" className="text-[13px] text-[#3f3d38]">
                {hardware.claim}
              </p>
            </section>

            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">锚定交易</h2>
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
                {shownAudit?.anchorNote || "尚无锚定记录"}
              </p>
            </section>

            <section>
              <h2 className="text-xs tracking-wide text-[#8a867c]">推理来源</h2>
              <p data-testid="inference-source" className="mt-1 text-[13px]">
                {inferenceText}
              </p>
            </section>
          </div>

          <div className="mt-6">
            <DialogClose asChild>
              <Button variant="outline" aria-label="关闭">
                关闭
              </Button>
            </DialogClose>
          </div>
        </DrawerContent>
      </Dialog>
    </div>
  );
}
