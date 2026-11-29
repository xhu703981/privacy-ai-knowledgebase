import { useEffect, useMemo, useState } from "react";
import { FileUp, ShieldAlert, ShieldCheck, ShieldEllipsis } from "lucide-react";
import pin from "./trust/pinned-trust.json";
import {
  b64ToBytes,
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
import { chunkText, retrieve } from "@rag";
import { loadConfig, type PublicConfig } from "./lib/config";
import { extractPdfText } from "./lib/pdf";
import { Button } from "./components/ui/button";
import { Input } from "./components/ui/input";
import { Textarea } from "./components/ui/textarea";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "./components/ui/dialog";

/**
 * 员工工作台。
 *
 * 客户工程走读时看两个点：
 *   1. bootstrap()：页面加载后先核验证书，通过才把 lock 设为 verified。失败则输入框保持禁用。
 *   2. send()：问题和检索片段在浏览器里混合加密，发给盲路由的 messages 是 Base64 密文。
 * 算法本身在 shared/protocol.js，浏览器和飞地用的是同一份。
 */

type LockState = "verifying" | "verified" | "failed";

type Doc = {
  name: string;
  chunks: KnowledgeChunk[];
};

type Usage = {
  requests: number;
  ciphertextBytesIn: number;
  ciphertextBytesOut: number;
  lastRequestAt: string | null;
  plaintextLogged: boolean;
};

type Tenant = {
  id: string;
  name: string;
  plan: string;
};

type ChatItem =
  | { id: string; role: "user"; content: string; snippets: RetrievedChunk[] }
  | {
      id: string;
      role: "assistant";
      content?: string;
      withheld?: boolean;
      provider?: string;
      stub?: boolean;
      model?: string;
      receipt?: { ok: true; body: ReceiptBody } | { ok: false; reason: string };
      reason?: string;
    };

const EMPTY_REQUEST = "尚未发送。发送后，这里的 JSON 应与 F12 → Network → chat/completions 的请求体一致，messages 为不可读的 Base64。";

function flipFirstChar(value: string) {
  const next = value.startsWith("A") ? "B" : "A";
  return next + value.slice(1);
}

export function App() {
  const [config, setConfig] = useState<PublicConfig | null>(null);
  const [lock, setLock] = useState<LockState>("verifying");
  const [lockReason, setLockReason] = useState("正在向机密推理节点索取硬件证明与加密公钥。");
  const [report, setReport] = useState<AttestationReport | null>(null);
  const [teePublicKey, setTeePublicKey] = useState("");
  const [dialogOpen, setDialogOpen] = useState(false);
  const [docs, setDocs] = useState<Doc[]>([]);
  const [kbError, setKbError] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [tenant, setTenant] = useState<Tenant | null>(null);
  const [usage, setUsage] = useState<Usage | null>(null);
  const [authError, setAuthError] = useState("");
  const [model, setModel] = useState("deepseek-chat");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [chatError, setChatError] = useState("");
  const [items, setItems] = useState<ChatItem[]>([]);
  const [lastRequest, setLastRequest] = useState(EMPTY_REQUEST);

  const chunks = useMemo(() => docs.flatMap((doc) => doc.chunks), [docs]);

  async function bootstrap(active: PublicConfig) {
    setLock("verifying");
    setLockReason("正在向机密推理节点索取硬件证明与加密公钥。");
    setTeePublicKey("");
    try {
      const response = await fetch(`${active.teeUrl}/v1/attestation`, { cache: "no-store" });
      if (!response.ok) throw new Error(`证明节点返回 ${response.status}`);
      const attestation = (await response.json()) as AttestationReport;
      setReport(attestation);
      const verdict = await verifyAttestation(attestation, pin);
      if (!verdict.ok) {
        setLock("failed");
        setLockReason(verdict.reason);
        return;
      }
      setTeePublicKey(verdict.publicKey);
      setLock("verified");
      setLockReason("硬件证明已通过。提问与检索片段会在离开页面前被加密。");
    } catch (error) {
      setLock("failed");
      setLockReason(error instanceof Error ? error.message : "无法连接证明节点");
    }
  }

  async function refreshTenant(active: PublicConfig, key: string) {
    const headers = { Authorization: `Bearer ${key}` };
    const [tenantRes, usageRes] = await Promise.all([
      fetch(`${active.routerUrl}/v1/tenants/me`, { headers }),
      fetch(`${active.routerUrl}/v1/usage`, { headers }),
    ]);
    if (tenantRes.status === 401 || usageRes.status === 401) {
      setTenant(null);
      setUsage(null);
      setAuthError("盲路由不接受这把企业 API Key。");
      return;
    }
    if (!tenantRes.ok || !usageRes.ok) {
      setAuthError("暂时读不到租户或用量。");
      return;
    }
    setAuthError("");
    setTenant((await tenantRes.json()) as Tenant);
    setUsage((await usageRes.json()) as Usage);
  }

  useEffect(() => {
    void (async () => {
      const next = await loadConfig();
      setConfig(next);
      setApiKey(next.demoApiKey);
      await bootstrap(next);
    })();
  }, []);

  useEffect(() => {
    if (!config || !apiKey) return;
    void refreshTenant(config, apiKey);
  }, [config, apiKey]);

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
          setKbError(`${file.name} 没有提取到文本。`);
          continue;
        }
        nextDocs.push({ name: file.name, chunks: parts });
      } catch (error) {
        setKbError(`${file.name} 解析失败：${error instanceof Error ? error.message : "未知错误"}`);
      }
    }
    if (nextDocs.length) {
      setDocs((current) => {
        const names = new Set(nextDocs.map((doc) => doc.name));
        return [...current.filter((doc) => !names.has(doc.name)), ...nextDocs];
      });
    }
  }

  async function runDrill(kind: "tamper" | "wrong-pin") {
    if (!report) return;
    const tamperedReport =
      kind === "tamper" ? { ...report, encryptionPublicKey: flipFirstChar(String(report.encryptionPublicKey)) } : report;
    const tamperedPin = kind === "wrong-pin" ? { ...pin, verifyingKey: flipFirstChar(pin.verifyingKey) } : pin;
    const verdict = await verifyAttestation(tamperedReport, tamperedPin);
    setReport(tamperedReport);
    setTeePublicKey("");
    setLock("failed");
    setLockReason(verdict.ok ? "演练异常：篡改后竟然通过，聊天已强制关闭。" : `失败关闭：${verdict.reason}`);
  }

  async function send() {
    if (!config || lock !== "verified" || !teePublicKey || busy) return;
    const question = input.trim();
    if (!question) return;
    setBusy(true);
    setChatError("");
    setInput("");

    // 检索发生在浏览器里。只有命中的片段进入 inner，未命中的段落不离开这台电脑。
    const snippets = retrieve(question, chunks, 1);
    const snippetBlock = snippets.length
      ? snippets
          .map(
            (snippet, index) =>
              `【片段${index + 1}｜${snippet.source}｜相关度 ${snippet.score.toFixed(2)}】\n${snippet.text}`,
          )
          .join("\n\n")
      : "（本次没有检索到私有片段）";
    const inner = {
      model,
      messages: [
        {
          role: "system",
          content: `你是企业机密助手。只能依据下面由浏览器本地检索出的私有片段回答。这些片段会和问题一起加密后才离开浏览器。\n\n${snippetBlock}`,
        },
        { role: "user", content: question },
      ],
    };

    setItems((current) => [
      ...current,
      { id: crypto.randomUUID(), role: "user", content: question, snippets },
    ]);

    try {
      // 临时密钥对只活在这次请求的内存里。公钥随密文交出，私钥用来解开飞地的回包。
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
        model,
        ephemeralPublicKey: ephemeral.publicB64,
        nonce: sealed.nonce,
        messages: sealed.ciphertext,
      };
      const raw = JSON.stringify(requestBody);
      const sensitive = [question, ...snippets.map((snippet) => snippet.text)].filter(Boolean);
      if (sensitive.some((piece) => raw.includes(piece))) {
        throw new Error("客户端自检失败：请求体含有明文，已中止发送。");
      }
      setLastRequest(JSON.stringify(requestBody, null, 2));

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
        setChatError(data.message || data.error || `盲路由返回 ${response.status}`);
        return;
      }

      // 只用核验通过的飞地公钥解密。不采用响应里临时冒出来的公钥。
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
        setItems((current) => [
          ...current,
          {
            id: crypto.randomUUID(),
            role: "assistant",
            withheld: true,
            reason: receipt.reason,
            receipt,
          },
        ]);
        return;
      }
      setItems((current) => [
        ...current,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: opened.content,
          provider: opened.provider,
          stub: opened.stub,
          model: opened.model,
          receipt,
        },
      ]);
      await refreshTenant(config, apiKey.trim());
    } catch (error) {
      setChatError(error instanceof Error ? error.message : "发送失败");
    } finally {
      setBusy(false);
    }
  }

  const lockTone =
    lock === "verified"
      ? "border-emerald-300/40 bg-emerald-400/15 text-emerald-100"
      : lock === "failed"
        ? "border-red-300/40 bg-red-500/15 text-red-100"
        : "border-amber-200/30 bg-amber-300/10 text-amber-50";

  return (
    <div className="min-h-screen text-ink">
      <div className="mx-auto grid min-h-screen max-w-7xl lg:grid-cols-[320px_1fr]">
        <aside className="bg-moss text-paper lg:min-h-screen">
          <div className="flex h-full flex-col gap-6 px-5 py-6">
            <div>
              <p className="font-mono text-[11px] uppercase tracking-[0.22em] text-emerald-200/70">Privacy AI</p>
              <h1 className="mt-1 text-2xl font-semibold">盲路由工作台</h1>
              <p className="mt-2 text-sm leading-6 text-white/65">员工问题先在浏览器加密。路由只认租户、只搬密文。</p>
            </div>

            <button
              type="button"
              data-testid="lock-button"
              aria-label="查看硬件指纹与加密公钥"
              onClick={() => setDialogOpen(true)}
              className={`rounded-2xl border px-4 py-4 text-left ${lockTone}`}
            >
              <div className="flex items-center gap-3">
                {lock === "verified" ? (
                  <ShieldCheck className="h-8 w-8" />
                ) : lock === "failed" ? (
                  <ShieldAlert className="h-8 w-8" />
                ) : (
                  <ShieldEllipsis className="h-8 w-8" />
                )}
                <div>
                  <p data-testid="lock-status" data-state={lock} className="text-base font-semibold">
                    {lock === "verified" ? "机密通道已建立" : lock === "failed" ? "核验失败，聊天已关闭" : "正在核验硬件证明"}
                  </p>
                  <p className="text-xs text-white/60">点击查看硬件指纹与加密公钥</p>
                </div>
              </div>
            </button>
            <p data-testid="lock-reason" className="text-xs leading-5 text-white/70">
              {lockReason}
            </p>

            <div className="space-y-2">
              <p className="text-xs uppercase tracking-wider text-white/45">企业租户</p>
              <p data-testid="tenant-name" className="text-sm">
                {tenant ? `${tenant.name} · ${tenant.plan}` : "尚未通过路由校验"}
              </p>
              <label className="block text-xs text-white/55" htmlFor="api-key">
                企业 API Key
              </label>
              <Input
                id="api-key"
                data-testid="api-key"
                aria-label="企业 API Key"
                value={apiKey}
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => setApiKey(event.target.value)}
              />
              {authError ? (
                <p data-testid="auth-error" className="text-xs text-red-200">
                  {authError}
                </p>
              ) : null}
              <p data-testid="usage-requests" className="font-mono text-xs text-emerald-100/80">
                请求 {usage?.requests ?? 0} · 密文入 {usage?.ciphertextBytesIn ?? 0} B · 出 {usage?.ciphertextBytesOut ?? 0} B
                {usage?.plaintextLogged === false ? " · 明文日志无" : ""}
              </p>
            </div>

            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <p className="text-xs uppercase tracking-wider text-white/45">本地知识库</p>
                <label className="cursor-pointer">
                  <input
                    data-testid="file-input"
                    aria-label="上传知识文件"
                    className="sr-only"
                    style={{ position: "absolute", width: 1, height: 1, padding: 0, margin: -1, overflow: "hidden", clip: "rect(0,0,0,0)", whiteSpace: "nowrap", border: 0 }}
                    type="file"
                    accept=".txt,.pdf,text/plain,application/pdf"
                    multiple
                    onChange={(event) => {
                      void onFiles(event.target.files);
                      event.target.value = "";
                    }}
                  />
                  <span className="inline-flex items-center gap-1 rounded-md border border-white/15 px-2 py-1 text-xs">
                    <FileUp className="h-3.5 w-3.5" />
                    上传 TXT / PDF
                  </span>
                </label>
              </div>
              {kbError ? (
                <p data-testid="kb-error" className="text-xs text-red-200">
                  {kbError}
                </p>
              ) : null}
              {docs.length === 0 ? (
                <p data-testid="kb-empty" className="text-sm leading-6 text-white/60">
                  还没有私有文件。文件只在这台浏览器里切块，命中的片段才会进入密文。
                </p>
              ) : (
                <ul data-testid="kb-list" className="space-y-2">
                  {docs.map((doc) => (
                    <li key={doc.name} data-testid="kb-file" className="rounded-lg bg-white/5 px-3 py-2 text-sm">
                      <div className="flex items-start justify-between gap-2">
                        <span>
                          {doc.name}
                          <span className="mt-1 block font-mono text-[11px] text-white/45">{doc.chunks.length} 段</span>
                        </span>
                        <button
                          type="button"
                          className="text-xs text-white/50"
                          aria-label={`移除 ${doc.name}`}
                          onClick={() => setDocs((current) => current.filter((item) => item.name !== doc.name))}
                        >
                          移除
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <p className="mt-auto font-mono text-[11px] leading-5 text-white/40">
              stream: false
              <br />
              路由 {config?.routerUrl ?? "…"}
              <br />
              飞地 {config?.teeUrl ?? "…"}
            </p>
          </div>
        </aside>

        <main className="flex min-h-screen flex-col px-4 py-5 sm:px-8">
          <header className="flex flex-wrap items-end justify-between gap-3 border-b border-mist pb-4">
            <div>
              <p className="text-xs uppercase tracking-[0.18em] text-copper">员工工作台</p>
              <h2 className="text-2xl font-semibold">把问题交给飞地，不交给路由</h2>
            </div>
            <label className="text-sm text-ink/70">
              计费模型标签
              <select
                data-testid="model-select"
                aria-label="计费模型标签"
                className="ml-2 h-10 rounded-md border border-mist bg-white px-2"
                value={model}
                onChange={(event) => setModel(event.target.value)}
              >
                <option value="deepseek-chat">deepseek-chat</option>
                <option value="qwen-plus">qwen-plus</option>
                <option value="local-stub">local-stub</option>
              </select>
            </label>
          </header>

          <section aria-label="对话" className="mt-5 flex-1 space-y-4">
            {items.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-mist bg-white/70 px-5 py-8 text-sm leading-7 text-ink/70">
                核验通过后，上传一份制度或笔记，再提问。浏览器会先检索相关段落，然后把问题和段落一起加密。盲路由看到的 messages 不是这段中文。
              </div>
            ) : null}
            {items.map((item) =>
              item.role === "user" ? (
                <article key={item.id} className="ml-auto max-w-3xl rounded-2xl bg-moss px-4 py-3 text-paper shadow-card">
                  <p className="text-xs text-emerald-200/70">你 · 本地明文，尚未离开浏览器时的样子</p>
                  <p data-testid="user-message" className="mt-1 whitespace-pre-wrap text-sm leading-6">
                    {item.content}
                  </p>
                  {item.snippets.length ? (
                    <div className="mt-3 space-y-2">
                      {item.snippets.map((snippet) => (
                        <p
                          key={snippet.id}
                          data-testid="retrieved-snippet"
                          className="rounded-lg bg-white/10 px-3 py-2 text-xs leading-5 text-white/80"
                        >
                          将写入密文的片段 · {snippet.source} · 相关度 {snippet.score.toFixed(2)}
                          <span className="mt-1 block text-white/90">{snippet.text}</span>
                        </p>
                      ))}
                    </div>
                  ) : (
                    <p className="mt-2 text-xs text-white/50">这次没有命中本地片段，密文里只有问题。</p>
                  )}
                </article>
              ) : (
                <article key={item.id} data-testid="assistant-message" className="max-w-3xl rounded-2xl bg-white px-4 py-3 shadow-card">
                  <p className="text-xs text-ink/45">
                    飞地回答
                    {item.stub ? " · 本地存根" : ""}
                    {item.provider ? ` · ${item.provider}` : ""}
                  </p>
                  {item.withheld ? (
                    <p data-testid="answer-withheld" className="mt-2 text-sm text-[#8d2d2d]">
                      回执未通过，回答已扣下。{item.reason}
                    </p>
                  ) : (
                    <p data-testid="assistant-text" className="mt-2 whitespace-pre-wrap text-sm leading-6">
                      {item.content}
                    </p>
                  )}
                  {item.receipt ? (
                    <div
                      data-testid="receipt"
                      data-state={item.receipt.ok ? "verified" : "failed"}
                      className="mt-3 rounded-xl bg-paper px-3 py-3 text-xs leading-5"
                    >
                      <p className="font-medium text-ink">
                        {item.receipt.ok ? "零留存回执已验证" : "零留存回执验证失败"}
                      </p>
                      {item.receipt.ok ? (
                        <>
                          <p data-testid="receipt-id" className="font-mono">
                            {item.receipt.body.receiptId}
                          </p>
                          <p>zeroRetention: true · plaintextPersisted: false · stream: false</p>
                          <p className="break-all font-mono text-[11px] text-ink/60">prompt {item.receipt.body.promptSha256}</p>
                          <p className="break-all font-mono text-[11px] text-ink/60">
                            completion {item.receipt.body.completionSha256}
                          </p>
                        </>
                      ) : (
                        <p>{item.receipt.reason}</p>
                      )}
                    </div>
                  ) : null}
                </article>
              ),
            )}
          </section>

          <section className="mt-4">
            <p className="mb-2 text-xs font-medium uppercase tracking-wider text-ink/45">发往盲路由的请求体</p>
            <pre
              data-testid="request-preview"
              aria-label="最近一次发往盲路由的请求体"
              className="max-h-40 overflow-auto rounded-xl bg-[#101815] p-3 font-mono text-[11px] leading-5 text-emerald-100"
            >
              {lastRequest}
            </pre>
          </section>

          <form
            className="mt-4"
            onSubmit={(event) => {
              event.preventDefault();
              void send();
            }}
          >
            {chatError ? (
              <p data-testid="chat-error" className="mb-2 text-sm text-[#8d2d2d]">
                {chatError}
              </p>
            ) : null}
            <Textarea
              data-testid="chat-input"
              aria-label="问题"
              placeholder={lock === "verified" ? "输入问题。Enter 发送，Shift + Enter 换行。" : "通道未建立，暂时不能提问。"}
              disabled={lock !== "verified" || busy}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send();
                }
              }}
            />
            <div className="mt-3 flex items-center justify-between gap-3">
              <p className="text-xs text-ink/50">整包加密，stream: false。F12 里不应搜到你的问题原文。</p>
              <Button data-testid="send-button" aria-label="发送" type="submit" disabled={lock !== "verified" || busy || !input.trim()}>
                {busy ? "正在加密…" : "发送"}
              </Button>
            </div>
          </form>
        </main>
      </div>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent data-testid="attestation-dialog">
          <DialogTitle>硬件指纹与加密公钥</DialogTitle>
          <DialogDescription>
            绿锁只在签名、测量值和 reportData 全部对上内置信任根之后点亮。证明结构是 mock TDX，quote 字段留给真实 DCAP 或 Phala 报告。
          </DialogDescription>
          <dl className="mt-4 space-y-3 text-sm">
            <div>
              <dt className="text-xs text-ink/50">硬件指纹</dt>
              <dd data-testid="hardware-fingerprint" className="break-all font-mono text-xs">
                {report?.hardwareFingerprint || "尚无"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink/50">加密公钥 X25519</dt>
              <dd data-testid="encryption-public-key" className="break-all font-mono text-xs">
                {String(report?.encryptionPublicKey || teePublicKey || "尚无")}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink/50">MRENCLAVE / MRSIGNER</dt>
              <dd className="break-all font-mono text-xs">
                {report?.mrEnclave || "—"}
                <br />
                {report?.mrSigner || "—"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-ink/50">签发 / 过期</dt>
              <dd className="font-mono text-xs">
                {report ? `${String(report.issuedAt)} → ${String(report.expiresAt)}` : "—"}
              </dd>
            </div>
          </dl>
          <div className="mt-5 flex flex-wrap gap-2">
            <Button
              data-testid="reverify"
              aria-label="重新核验"
              onClick={() => {
                if (config) void bootstrap(config);
              }}
            >
              重新核验
            </Button>
            <Button data-testid="drill-tamper" aria-label="演练篡改证明" variant="danger" onClick={() => void runDrill("tamper")}>
              演练篡改证明
            </Button>
            <Button
              data-testid="drill-wrong-pin"
              aria-label="演练错误信任根"
              variant="outline"
              onClick={() => void runDrill("wrong-pin")}
            >
              演练错误信任根
            </Button>
            <DialogClose asChild>
              <Button variant="outline" aria-label="关闭">
                关闭
              </Button>
            </DialogClose>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
