import { FormEvent, useEffect, useState } from "react";
import { Button } from "./components/ui/button";
import { Input } from "./components/ui/input";
import { Textarea } from "./components/ui/textarea";
import { loadConfig, type PublicConfig } from "./lib/config";
import {
  askVault,
  createWorkspace,
  deleteDocument,
  fetchDocuments,
  fetchVaultStatus,
  fetchWorkspaces,
  initVault,
  lockVault,
  unlockVault,
  uploadDocument,
  VaultLockedError,
  type VaultDocument,
  type VaultStatus,
  type Workspace,
} from "./lib/vault";

type Turn = { question: string; answer: string; sources: string[] };

export function App() {
  const [config, setConfig] = useState<PublicConfig | null>(null);
  const [status, setStatus] = useState<VaultStatus | null>(null);
  const [passphrase, setPassphrase] = useState("");
  const [chutesKey, setChutesKey] = useState("");
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState("general");
  const [documents, setDocuments] = useState<VaultDocument[]>([]);
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    loadConfig().then(async (next) => {
      setConfig(next);
      try {
        setStatus(await fetchVaultStatus(next.vaultUrl));
      } catch {
        setError("The local vault is not running.");
      }
    });
  }, []);

  async function refresh(url: string, selected = workspaceId) {
    const nextStatus = await fetchVaultStatus(url);
    setStatus(nextStatus);
    if (!nextStatus.unlocked) {
      setWorkspaces([]);
      setDocuments([]);
      return;
    }
    const nextWorkspaces = await fetchWorkspaces(url);
    setWorkspaces(nextWorkspaces);
    const chosen = nextWorkspaces.some((item) => item.id === selected) ? selected : nextWorkspaces[0]?.id || "general";
    setWorkspaceId(chosen);
    setDocuments(await fetchDocuments(url, chosen));
  }

  async function onCreate(event: FormEvent) {
    event.preventDefault();
    if (!config) return;
    setBusy(true);
    setError("");
    try {
      await initVault(config.vaultUrl, passphrase);
      await unlockVault(config.vaultUrl, passphrase);
      setPassphrase("");
      await refresh(config.vaultUrl);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The vault was not created.");
    } finally {
      setBusy(false);
    }
  }

  async function onUnlock(event: FormEvent) {
    event.preventDefault();
    if (!config) return;
    setBusy(true);
    setError("");
    try {
      await unlockVault(config.vaultUrl, passphrase);
      setPassphrase("");
      await refresh(config.vaultUrl);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The vault stayed locked.");
    } finally {
      setBusy(false);
    }
  }

  async function onLock() {
    if (!config) return;
    setBusy(true);
    setError("");
    try {
      await lockVault(config.vaultUrl);
      await refresh(config.vaultUrl);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The vault stayed unlocked.");
    } finally {
      setBusy(false);
    }
  }

  async function onUpload(fileList: FileList | null) {
    if (!config || !fileList?.length) return;
    setBusy(true);
    setError("");
    try {
      for (const file of Array.from(fileList)) {
        await uploadDocument(config.vaultUrl, workspaceId, file);
      }
      await refresh(config.vaultUrl, workspaceId);
    } catch (cause) {
      setError(cause instanceof VaultLockedError ? "The vault is locked." : cause instanceof Error ? cause.message : "The upload did not finish.");
    } finally {
      setBusy(false);
    }
  }

  async function onAsk(event: FormEvent) {
    event.preventDefault();
    if (!config) return;
    const trimmed = question.trim();
    if (!trimmed) return;
    setBusy(true);
    setError("");
    try {
      const result = await askVault(config.vaultUrl, workspaceId, trimmed, chutesKey.trim());
      setTurns((current) => [
        {
          question: trimmed,
          answer: result.answer,
          sources: result.chunks.map((chunk) => `${chunk.filename} · ${chunk.location}`),
        },
        ...current,
      ]);
      setQuestion("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Chutes did not answer.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto grid max-w-5xl gap-6 px-4 py-8">
      <header>
        <h1 className="text-2xl font-semibold">Enterprise knowledge base</h1>
        <p className="mt-2 max-w-3xl text-sm text-[#5c574e]">
          Your passphrase stays on this machine and opens the encrypted database. Search runs locally. The question and
          the matching passages are sent to Chutes with your own API key.
        </p>
      </header>

      <section className="grid gap-3 rounded-lg border border-[#e4e0d8] bg-white p-4">
        <div className="text-sm">
          Vault {status?.initialized ? "created" : "not created"} · {status?.unlocked ? "unlocked" : "locked"}
        </div>
        <form className="flex flex-wrap gap-2" onSubmit={status?.initialized ? onUnlock : onCreate}>
          <Input
            type="password"
            value={passphrase}
            onChange={(event) => setPassphrase(event.target.value)}
            placeholder="Vault passphrase"
            autoComplete="off"
            className="max-w-sm"
          />
          {status?.unlocked ? (
            <Button type="button" variant="outline" onClick={onLock} disabled={busy}>
              Lock
            </Button>
          ) : (
            <Button type="submit" disabled={busy || passphrase.length < 8}>
              {status?.initialized ? "Unlock" : "Create vault"}
            </Button>
          )}
        </form>
        <Input
          type="password"
          value={chutesKey}
          onChange={(event) => setChutesKey(event.target.value)}
          placeholder="Your Chutes API key"
          autoComplete="off"
          className="max-w-sm"
        />
      </section>

      {status?.unlocked ? (
        <section className="grid gap-4 rounded-lg border border-[#e4e0d8] bg-white p-4">
          <div className="flex flex-wrap items-center gap-2">
            <select
              className="h-10 rounded-md border border-[#e4e0d8] bg-white px-2 text-sm"
              value={workspaceId}
              onChange={async (event) => {
                const next = event.target.value;
                setWorkspaceId(next);
                if (config) setDocuments(await fetchDocuments(config.vaultUrl, next));
              }}
            >
              {workspaces.map((workspace) => (
                <option key={workspace.id} value={workspace.id}>
                  {workspace.name} ({workspace.documentCount})
                </option>
              ))}
            </select>
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={async () => {
                if (!config) return;
                const name = window.prompt("Workspace name") || "";
                if (!name.trim()) return;
                const created = await createWorkspace(config.vaultUrl, name.trim());
                await refresh(config.vaultUrl, created.id);
              }}
            >
              New workspace
            </Button>
            <label className="text-sm">
              <input
                type="file"
                className="text-sm"
                multiple
                onChange={(event) => {
                  onUpload(event.target.files);
                  event.target.value = "";
                }}
              />
            </label>
          </div>
          <ul className="grid gap-1 text-sm">
            {documents.map((document) => (
              <li key={document.id} className="flex items-center justify-between gap-2">
                <span>
                  {document.filename} · {document.chunkCount} chunks
                </span>
                <button
                  type="button"
                  className="text-xs text-[#8d2d2d]"
                  onClick={async () => {
                    if (!config) return;
                    await deleteDocument(config.vaultUrl, document.id);
                    await refresh(config.vaultUrl, workspaceId);
                  }}
                >
                  Delete
                </button>
              </li>
            ))}
          </ul>
          <form className="grid gap-2" onSubmit={onAsk}>
            <Textarea
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="Ask about the company documents"
              rows={3}
            />
            <Button type="submit" disabled={busy || !question.trim() || !chutesKey.trim()}>
              Ask Chutes
            </Button>
          </form>
        </section>
      ) : null}

      {error ? <p className="text-sm text-[#8d2d2d]">{error}</p> : null}

      <section className="grid gap-4">
        {turns.map((turn) => (
          <article key={`${turn.question}-${turn.answer.slice(0, 24)}`} className="grid gap-2 rounded-lg bg-white p-4">
            <h2 className="text-sm font-medium">{turn.question}</h2>
            <p className="whitespace-pre-wrap text-sm">{turn.answer}</p>
            {turn.sources.length ? <p className="text-xs text-[#5c574e]">{turn.sources.join(" · ")}</p> : null}
          </article>
        ))}
      </section>
    </main>
  );
}
