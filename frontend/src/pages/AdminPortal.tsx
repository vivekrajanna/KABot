import React, { useEffect, useState } from "react";
import {
  Upload,
  Trash2,
  RefreshCw,
  FileText,
  ThumbsUp,
  ThumbsDown,
  Code2,
  CheckCircle2,
  Eye,
  Plus,
  LogOut,
  ExternalLink,
  Copy,
  Check,
  AlertCircle,
  Sparkles,
  Play,
} from "lucide-react";
import {
  apiFetch,
  getAdminToken,
  setAdminToken,
  type BatchItem,
  type DocumentItem,
  type EvalCaseItem,
  type QALogItem,
  type Workspace,
} from "../lib/api";

type Tab = "docs" | "feedback" | "verified" | "evals" | "embed";

const AuthorizedImage: React.FC<{ src: string; alt: string; className?: string }> = ({
  src,
  alt,
  className,
}) => {
  const [blobUrl, setBlobUrl] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let createdUrl: string | null = null;
    const token = getAdminToken();
    fetch(src, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
      .then((r) => (r.ok ? r.blob() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((blob) => {
        if (!active) return;
        createdUrl = URL.createObjectURL(blob);
        setBlobUrl(createdUrl);
      })
      .catch(() => {
        if (active) setBlobUrl(null);
      });

    return () => {
      active = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [src]);

  if (!blobUrl) {
    return (
      <div className="flex h-48 items-center justify-center rounded bg-slate-100 text-xs text-slate-400">
        Loading preview...
      </div>
    );
  }
  return <img src={blobUrl} alt={alt} className={className} />;
};

export const AdminPortal: React.FC = () => {
  const [token, setToken] = useState<string | null>(getAdminToken());
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState("");

  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [wsId, setWsId] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>("docs");

  const [docs, setDocs] = useState<DocumentItem[]>([]);
  const [batches, setBatches] = useState<BatchItem[]>([]);
  const [analytics, setAnalytics] = useState<any>(null);
  const [qaLogs, setQaLogs] = useState<QALogItem[]>([]);
  const [voteFilter, setVoteFilter] = useState<"all" | "down" | "up">("all");
  const [verifiedQAs, setVerifiedQAs] = useState<any[]>([]);
  const [evalCases, setEvalCases] = useState<EvalCaseItem[]>([]);
  const [runningEvals, setRunningEvals] = useState(false);
  const [evalSummary, setEvalSummary] = useState<any>(null);
  const [proposalDrafts, setProposalDrafts] = useState<
    Record<number, { answer: string; mustContain: string }>
  >({});
  const [busyProposalId, setBusyProposalId] = useState<number | null>(null);

  const [uploadTags, setUploadTags] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadBanner, setUploadBanner] = useState("");

  // Parse Inspector modal state
  const [inspectDoc, setInspectDoc] = useState<any | null>(null);
  const [editingChunkId, setEditingChunkId] = useState<number | null>(null);
  const [editingChunkText, setEditingChunkText] = useState("");

  // Verified Q&A modal/form state
  const [vqaQuestion, setVqaQuestion] = useState("");
  const [vqaAnswer, setVqaAnswer] = useState("");
  const [vqaDocId, setVqaDocId] = useState<string>("");
  const [vqaPage, setVqaPage] = useState<string>("1");

  // Embed & Security settings state
  const [botName, setBotName] = useState("");
  const [greeting, setGreeting] = useState("");
  const [primaryColor, setPrimaryColor] = useState("#2563eb");
  const [allowedOrigins, setAllowedOrigins] = useState("*");
  const [systemPromptOverride, setSystemPromptOverride] = useState("");
  const [copied, setCopied] = useState<string | null>(null);
  const [curPw, setCurPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [pwStatus, setPwStatus] = useState("");

  const activeWs = workspaces.find((w) => w.id === wsId) || null;

  const loadWorkspaces = async () => {
    const list = await apiFetch<Workspace[]>("/api/v1/admin/workspaces", { admin: true });
    setWorkspaces(list);
    if (list.length > 0 && !wsId) {
      setWsId(list[0].id);
    }
  };

  const loadWorkspaceData = async (targetWsId: number) => {
    const [docList, batchList, stats, logs, vqas, evals] = await Promise.all([
      apiFetch<DocumentItem[]>(`/api/v1/admin/workspaces/${targetWsId}/documents`, { admin: true }),
      apiFetch<BatchItem[]>(`/api/v1/admin/workspaces/${targetWsId}/batches`, { admin: true }),
      apiFetch<any>(`/api/v1/admin/workspaces/${targetWsId}/analytics`, { admin: true }),
      apiFetch<QALogItem[]>(
        `/api/v1/admin/workspaces/${targetWsId}/qa-logs?vote=${voteFilter}`,
        { admin: true }
      ),
      apiFetch<any[]>(`/api/v1/admin/workspaces/${targetWsId}/verified-qas`, { admin: true }),
      apiFetch<EvalCaseItem[]>(`/api/v1/admin/workspaces/${targetWsId}/eval-cases`, { admin: true }),
    ]);
    setDocs(docList);
    setBatches(batchList);
    setAnalytics(stats);
    setQaLogs(logs);
    setVerifiedQAs(vqas);
    setEvalCases(evals);
    setProposalDrafts((prev) => {
      const next = { ...prev };
      for (const log of logs) {
        const prop = log.feedback?.proposal;
        if (prop && !next[prop.id] && prop.status === "pending_review") {
          next[prop.id] = {
            answer: prop.suggested_answer || "",
            mustContain: (prop.suggested_eval?.must_contain || []).join(", "),
          };
        }
      }
      return next;
    });
  };

  useEffect(() => {
    if (token) {
      loadWorkspaces().catch(() => {
        setAdminToken(null);
        setToken(null);
      });
    }
  }, [token]);

  useEffect(() => {
    if (token && wsId) {
      setEvalSummary(null);
      setUploadBanner("");
      loadWorkspaceData(wsId).catch(() => {});
    }
  }, [token, wsId, voteFilter]);

  useEffect(() => {
    if (activeWs) {
      setBotName(activeWs.bot_name);
      setGreeting(activeWs.greeting);
      setPrimaryColor(activeWs.primary_color);
      setAllowedOrigins((activeWs.allowed_origins || ["*"]).join(", "));
      setSystemPromptOverride(activeWs.system_prompt_override || "");
    }
  }, [activeWs?.id]);

  // Poll every 2.5s while any batch/document is parsing OR an AI remediation proposal is generating
  const hasActiveWork =
    docs.some((d) => d.status === "queued" || d.status === "parsing") ||
    batches.some((b) => b.queued_count > 0) ||
    qaLogs.some((l) => l.feedback?.proposal?.status === "generating");

  useEffect(() => {
    if (!token || !wsId || !hasActiveWork) return;
    const timer = setInterval(() => {
      loadWorkspaceData(wsId).catch(() => {});
    }, 2500);
    return () => clearInterval(timer);
  }, [token, wsId, hasActiveWork]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError("");
    try {
      const res = await apiFetch<{ access_token: string }>("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      setAdminToken(res.access_token);
      setToken(res.access_token);
    } catch (err: any) {
      setAuthError(err.message || "Login failed");
    }
  };

  const handleUpload = async (files: FileList | null) => {
    if (!files || !wsId) return;
    setUploading(true);
    setUploadBanner("");
    try {
      let totalQueued = 0;
      let totalDupes = 0;
      let totalSkipped = 0;
      for (const file of Array.from(files)) {
        const fd = new FormData();
        fd.append("file", file);
        if (uploadTags.trim()) fd.append("tags", uploadTags.trim());
        const res = await apiFetch<any>(`/api/v1/admin/workspaces/${wsId}/upload`, {
          method: "POST",
          body: fd,
          admin: true,
        });
        totalQueued += res.queued || 0;
        totalDupes += res.duplicates || 0;
        totalSkipped += res.skipped || 0;
      }
      setUploadBanner(
        `Queued ${totalQueued} PDF(s) for OCRia-nano-1 parsing` +
          (totalDupes ? ` · ${totalDupes} duplicate(s) skipped` : "") +
          (totalSkipped ? ` · ${totalSkipped} non-PDF/unsafe file(s) skipped` : "")
      );
      await loadWorkspaceData(wsId);
    } catch (err: any) {
      setUploadBanner(`Upload failed: ${err.message}`);
    } finally {
      setUploading(false);
    }
  };

  const openInspector = async (docId: number) => {
    const detail = await apiFetch<any>(`/api/v1/admin/documents/${docId}`, { admin: true });
    setInspectDoc(detail);
    setEditingChunkId(null);
  };

  const saveChunkEdit = async (chunkId: number) => {
    await apiFetch(`/api/v1/admin/chunks/${chunkId}`, {
      method: "PATCH",
      admin: true,
      body: JSON.stringify({ content: editingChunkText }),
    });
    setEditingChunkId(null);
    if (inspectDoc) await openInspector(inspectDoc.id);
  };

  const deleteDocument = async (docId: number) => {
    if (!confirm("Permanently delete this PDF and all parsed content, chunks, and citations?")) return;
    await apiFetch(`/api/v1/admin/documents/${docId}`, { method: "DELETE", admin: true });
    if (wsId) await loadWorkspaceData(wsId);
  };

  const reparseDocument = async (docId: number, dpi?: number, tableModel?: string) => {
    const cfg: Record<string, unknown> = {};
    if (dpi) cfg.dpi = dpi;
    if (tableModel) cfg.table_model = tableModel;
    await apiFetch(`/api/v1/admin/documents/${docId}/reparse`, {
      method: "POST",
      admin: true,
      body: JSON.stringify(cfg),
    });
    setInspectDoc(null);
    if (wsId) await loadWorkspaceData(wsId);
  };

  const createVerifiedQA = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!wsId || !vqaQuestion.trim() || !vqaAnswer.trim()) return;
    await apiFetch(`/api/v1/admin/workspaces/${wsId}/verified-qas`, {
      method: "POST",
      admin: true,
      body: JSON.stringify({
        question: vqaQuestion.trim(),
        answer: vqaAnswer.trim(),
        source_document_id: vqaDocId ? Number(vqaDocId) : null,
        source_page_num: vqaPage ? Number(vqaPage) : null,
      }),
    });
    setVqaQuestion("");
    setVqaAnswer("");
    await loadWorkspaceData(wsId);
  };

  const saveEmbedSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!wsId) return;
    await apiFetch(`/api/v1/admin/workspaces/${wsId}`, {
      method: "PATCH",
      admin: true,
      body: JSON.stringify({
        bot_name: botName,
        greeting,
        primary_color: primaryColor,
        allowed_origins: allowedOrigins
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        system_prompt_override: systemPromptOverride.trim() || null,
      }),
    });
    await loadWorkspaces();
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setPwStatus("");
    try {
      await apiFetch("/api/v1/auth/change-password", {
        method: "POST",
        admin: true,
        body: JSON.stringify({ current_password: curPw, new_password: newPw }),
      });
      setCurPw("");
      setNewPw("");
      setPwStatus("Password updated successfully.");
    } catch (err: any) {
      setPwStatus(`Error: ${err.message || "Failed to update password"}`);
    }
  };

  const copyText = (key: string, text: string) => {
    navigator.clipboard.writeText(text);
    setCopied(key);
    setTimeout(() => setCopied(null), 1500);
  };

  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-100 p-4">
        <form
          onSubmit={handleLogin}
          className="w-full max-w-sm rounded-2xl border border-slate-200 bg-white p-6 shadow-sm space-y-4"
        >
          <div>
            <h1 className="text-xl font-bold text-slate-900">KA Bot Admin</h1>
            <p className="text-xs text-slate-500 mt-1">
              Sign in to upload PDFs, inspect parses, and review employee answers.
            </p>
          </div>
          {authError && (
            <div className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700">
              {authError}
            </div>
          )}
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Email</label>
            <input
              type="email"
              required
              placeholder="admin@kabot.local"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Password</label>
            <input
              type="password"
              required
              placeholder="Enter admin password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>
          <button
            type="submit"
            className="w-full rounded-lg bg-blue-600 py-2 text-sm font-semibold text-white hover:bg-blue-700"
          >
            Sign In
          </button>
          <div className="text-center text-xs text-slate-400">
            <a href="/chat" className="text-blue-600 hover:underline">
              Open Employee Chat →
            </a>
          </div>
        </form>
      </div>
    );
  }

  const origin = window.location.origin;
  const widgetSnippet = activeWs
    ? `<script src="${origin}/widget.js" data-bot-key="${activeWs.embed_key}"></script>`
    : "";
  const iframeSnippet = activeWs
    ? `<iframe src="${origin}/embed?key=${activeWs.embed_key}" style="width:100%;height:620px;border:1px solid #e2e8f0;border-radius:12px;"></iframe>`
    : "";

  return (
    <div className="min-h-screen bg-slate-50">
      {/* Top Navbar */}
      <header className="border-b border-slate-200 bg-white px-6 py-3">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="text-base font-bold text-slate-900">KA Bot Admin</span>
            <select
              value={wsId ?? ""}
              onChange={(e) => setWsId(Number(e.target.value))}
              className="rounded-lg border border-slate-300 bg-slate-50 px-2.5 py-1.5 text-xs font-medium"
            >
              {workspaces.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={async () => {
                const name = prompt("New company / workspace name:");
                if (!name?.trim()) return;
                const created = await apiFetch<Workspace>("/api/v1/admin/workspaces", {
                  method: "POST",
                  admin: true,
                  body: JSON.stringify({ name: name.trim() }),
                });
                await loadWorkspaces();
                setWsId(created.id);
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <Plus className="h-3.5 w-3.5" /> Workspace
            </button>
          </div>
          <div className="flex items-center gap-3">
            {activeWs && (
              <a
                href={`/chat?key=${encodeURIComponent(activeWs.embed_key)}`}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg bg-blue-50 px-3 py-1.5 text-xs font-semibold text-blue-700 hover:bg-blue-100"
              >
                Open Employee Chat <ExternalLink className="h-3.5 w-3.5" />
              </a>
            )}
            <button
              type="button"
              onClick={() => {
                setAdminToken(null);
                setToken(null);
              }}
              className="inline-flex items-center gap-1 text-xs text-slate-500 hover:text-slate-800"
            >
              <LogOut className="h-3.5 w-3.5" /> Sign Out
            </button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-6xl px-6 py-6 space-y-6">
        {/* KPI Strip */}
        {analytics && (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="text-xs text-slate-500">Indexed PDFs</div>
              <div className="mt-1 text-2xl font-bold text-slate-900">
                {analytics.indexed_documents}
                <span className="text-xs font-normal text-slate-400">
                  {" "}
                  / {analytics.total_documents}
                </span>
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="text-xs text-slate-500">Questions Asked</div>
              <div className="mt-1 text-2xl font-bold text-slate-900">
                {analytics.total_questions}
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="text-xs text-slate-500">Upvotes / Rate</div>
              <div className="mt-1 text-2xl font-bold text-emerald-600">
                {analytics.upvotes}
                <span className="text-xs font-normal text-slate-500">
                  {analytics.upvote_rate !== null ? ` (${analytics.upvote_rate}%)` : ""}
                </span>
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="text-xs text-slate-500">Unresolved Downvotes</div>
              <div className="mt-1 text-2xl font-bold text-rose-600">
                {analytics.unresolved_downvotes}
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="text-xs text-slate-500">Answer Engine</div>
              <div className="mt-1 truncate text-sm font-semibold text-slate-800">
                {analytics.llm_provider === "none" ? "Zero-LLM Extractive" : analytics.llm_provider}
              </div>
              <div className="text-[11px] text-slate-400">OCR: ocria-nano-1</div>
            </div>
          </div>
        )}

        {/* Tabs */}
        <div className="flex flex-wrap gap-2 border-b border-slate-200">
          {(
            [
              ["docs", "Knowledge Articles (PDF / ZIP)"],
              [
                "feedback",
                `Q&A Review & Votes${
                  analytics?.pending_remediations
                    ? ` (${analytics.pending_remediations} AI fixes)`
                    : ""
                }`,
              ],
              ["verified", "Verified Q&A Overrides"],
              ["evals", `Golden Evals (${evalCases.length})`],
              ["embed", "Standalone & Widget Embed"],
            ] as [Tab, string][]
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`border-b-2 px-4 py-2.5 text-sm font-medium transition ${
                tab === id
                  ? "border-blue-600 text-blue-600"
                  : "border-transparent text-slate-500 hover:text-slate-800"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* TAB 1: Documents & Bulk ZIP */}
        {tab === "docs" && (
          <div className="space-y-5">
            <div className="rounded-xl border-2 border-dashed border-slate-300 bg-white p-6">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
                <div>
                  <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                    <Upload className="h-4 w-4 text-blue-600" />
                    Upload Knowledge Article PDFs or a Bulk .ZIP Archive (100s of PDFs)
                  </div>
                  <p className="mt-1 text-xs text-slate-500">
                    Parsed locally on CPU using LiteParse + OCRia-nano-1. Subfolders inside a ZIP become tags automatically; duplicates are skipped via SHA-256.
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    placeholder="Optional tags (e.g. 2026, HR)"
                    value={uploadTags}
                    onChange={(e) => setUploadTags(e.target.value)}
                    className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                  <label className="cursor-pointer rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700">
                    {uploading ? "Uploading..." : "Select PDF / ZIP"}
                    <input
                      type="file"
                      accept=".pdf,.zip"
                      multiple
                      disabled={uploading}
                      className="hidden"
                      onChange={(e) => handleUpload(e.target.files)}
                    />
                  </label>
                </div>
              </div>
              {uploadBanner && (
                <div className="mt-3 rounded-lg bg-blue-50 px-3 py-2 text-xs text-blue-800">
                  {uploadBanner}
                </div>
              )}
            </div>

            {/* Active / Recent Batches */}
            {batches.length > 0 && (
              <div className="rounded-xl border border-slate-200 bg-white p-4 space-y-3">
                <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Recent Upload Batches
                </div>
                <div className="space-y-2">
                  {batches.slice(0, 5).map((b) => {
                    const done = b.indexed_count + b.failed_count;
                    const activeTotal = b.indexed_count + b.failed_count + b.queued_count;
                    const pct = activeTotal > 0 ? Math.round((done / activeTotal) * 100) : 100;
                    return (
                      <div
                        key={b.id}
                        className="rounded-lg border border-slate-100 bg-slate-50 p-3 text-xs"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-slate-800">{b.source_filename}</span>
                          <div className="flex items-center gap-2">
                            <span className="text-slate-600">
                              {b.indexed_count} indexed · {b.queued_count} queued · {b.failed_count} failed
                              {b.duplicate_count ? ` · ${b.duplicate_count} dup` : ""}
                            </span>
                            {b.failed_count > 0 && (
                              <button
                                type="button"
                                onClick={async () => {
                                  await apiFetch(`/api/v1/admin/batches/${b.id}/retry-failed`, {
                                    method: "POST",
                                    admin: true,
                                  });
                                  if (wsId) loadWorkspaceData(wsId);
                                }}
                                className="rounded bg-amber-100 px-2 py-0.5 font-medium text-amber-800 hover:bg-amber-200"
                              >
                                Retry failed
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={async () => {
                                if (!confirm("Delete this entire batch and all its PDFs?")) return;
                                await apiFetch(`/api/v1/admin/batches/${b.id}`, {
                                  method: "DELETE",
                                  admin: true,
                                });
                                if (wsId) loadWorkspaceData(wsId);
                              }}
                              className="text-rose-600 hover:underline"
                            >
                              Delete batch
                            </button>
                          </div>
                        </div>
                        <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
                          <div
                            className="h-full bg-blue-600 transition-all"
                            style={{ width: `${pct}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Document Table */}
            <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-slate-500 uppercase">
                  <tr>
                    <th className="px-4 py-3">Document</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3">Pages / Chunks</th>
                    <th className="px-4 py-3">Tags</th>
                    <th className="px-4 py-3 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {docs.map((doc) => (
                    <tr key={doc.id} className="hover:bg-slate-50">
                      <td className="px-4 py-3 font-medium text-slate-900">
                        <div className="flex items-center gap-2">
                          <FileText className="h-4 w-4 text-slate-400" />
                          <div>
                            <div>{doc.filename}</div>
                            {doc.error_message && (
                              <div className="text-[11px] text-rose-600 flex items-center gap-1">
                                <AlertCircle className="h-3 w-3" /> {doc.error_message}
                              </div>
                            )}
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`inline-flex rounded-full px-2 py-0.5 font-semibold ${
                              doc.status === "indexed"
                                ? "bg-emerald-100 text-emerald-700"
                                : doc.status === "failed"
                                  ? "bg-rose-100 text-rose-700"
                                  : "bg-amber-100 text-amber-700"
                            }`}
                          >
                            {doc.status}
                          </span>
                          {doc.needs_review && (
                            <span
                              className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800"
                              title={(doc.parse_warnings || []).join("\n")}
                            >
                              <AlertCircle className="h-3 w-3" /> Needs Review
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-3 text-slate-600">
                        {doc.page_count} pg · {doc.chunk_count ?? 0} chunks
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap gap-1">
                          {doc.tags.map((t) => (
                            <span
                              key={t}
                              className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-600"
                            >
                              {t}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-4 py-3 text-right space-x-2">
                        <button
                          type="button"
                          onClick={() => openInspector(doc.id)}
                          className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-slate-700 hover:bg-slate-100"
                        >
                          <Eye className="h-3.5 w-3.5" /> Inspect / Fix
                        </button>
                        <button
                          type="button"
                          onClick={() => reparseDocument(doc.id)}
                          className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-slate-700 hover:bg-slate-100"
                          title="Re-parse with OCRia-nano-1"
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => deleteDocument(doc.id)}
                          className="inline-flex items-center gap-1 rounded border border-rose-200 px-2 py-1 text-rose-600 hover:bg-rose-50"
                          title="Permanently delete PDF & parsed index"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </td>
                    </tr>
                  ))}
                  {docs.length === 0 && (
                    <tr>
                      <td colSpan={5} className="px-4 py-8 text-center text-slate-400">
                        No PDFs uploaded yet. Upload a PDF or ZIP archive above to get started.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* TAB 2: Q&A Review & Feedback */}
        {tab === "feedback" && (
          <div className="space-y-4">
            <div className="flex items-center gap-2">
              {(["all", "down", "up"] as const).map((v) => (
                <button
                  key={v}
                  type="button"
                  onClick={() => setVoteFilter(v)}
                  className={`rounded-lg px-3 py-1.5 text-xs font-semibold ${
                    voteFilter === v
                      ? "bg-slate-900 text-white"
                      : "bg-white border border-slate-200 text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {v === "all" ? "All Answers" : v === "down" ? "Downvoted 👎" : "Upvoted 👍"}
                </button>
              ))}
            </div>

            <div className="space-y-3">
              {qaLogs.map((log) => (
                <div
                  key={log.message_id}
                  className="rounded-xl border border-slate-200 bg-white p-4 space-y-2.5 text-xs"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="font-semibold text-slate-900 text-sm">
                        Q: {log.question}
                      </div>
                      <div className="text-[11px] text-slate-400 mt-0.5">
                        Channel: {log.channel} · Engine: {log.provider_used} · {log.latency_ms}ms
                      </div>
                    </div>
                    {log.feedback && (
                      <div className="flex items-center gap-2">
                        <span
                          className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 font-semibold ${
                            log.feedback.vote === 1
                              ? "bg-emerald-100 text-emerald-700"
                              : "bg-rose-100 text-rose-700"
                          }`}
                        >
                          {log.feedback.vote === 1 ? (
                            <ThumbsUp className="h-3 w-3" />
                          ) : (
                            <ThumbsDown className="h-3 w-3" />
                          )}
                          {log.feedback.reason || (log.feedback.vote === 1 ? "Upvoted" : "Downvoted")}
                        </span>
                        {log.feedback.vote === -1 && !log.feedback.resolved && (
                          <button
                            type="button"
                            onClick={async () => {
                              await apiFetch(`/api/v1/admin/feedback/${log.feedback!.id}`, {
                                method: "PATCH",
                                admin: true,
                                body: JSON.stringify({ resolved: true }),
                              });
                              if (wsId) loadWorkspaceData(wsId);
                            }}
                            className="rounded border border-slate-300 px-2 py-1 hover:bg-slate-100"
                          >
                            Mark Resolved
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  {log.feedback?.comment && (
                    <div className="rounded bg-rose-50 px-3 py-2 text-rose-800">
                      Employee note: "{log.feedback.comment}"
                    </div>
                  )}

                  <div className="rounded-lg bg-slate-50 p-3 text-slate-800 whitespace-pre-wrap">
                    {log.answer}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <div className="flex flex-wrap gap-1.5">
                      {log.citations.map((c) => (
                        <span
                          key={`${c.ref}-${c.document_id}-${c.page_num}`}
                          className={`rounded-full px-2 py-0.5 text-[11px] ${
                            c.source_deleted
                              ? "bg-slate-200 text-slate-500 line-through"
                              : "bg-blue-50 text-blue-700"
                          }`}
                        >
                          [{c.ref}] {c.filename} p.{c.page_num}
                          {c.source_deleted ? " (removed)" : ""}
                        </span>
                      ))}
                    </div>
                    <div className="flex items-center gap-2">
                      {log.feedback?.vote === -1 && !log.feedback.proposal && (
                        <button
                          type="button"
                          onClick={async () => {
                            await apiFetch(
                              `/api/v1/admin/feedback/${log.feedback!.id}/suggest-fix`,
                              { method: "POST", admin: true }
                            );
                            if (wsId) loadWorkspaceData(wsId);
                          }}
                          className="inline-flex items-center gap-1 rounded-lg bg-violet-600 px-2.5 py-1 font-medium text-white hover:bg-violet-700"
                        >
                          <Sparkles className="h-3.5 w-3.5" /> Generate AI Fix
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => {
                          setVqaQuestion(log.question);
                          setVqaAnswer(log.answer);
                          if (log.citations[0] && !log.citations[0].source_deleted) {
                            setVqaDocId(String(log.citations[0].document_id));
                            setVqaPage(String(log.citations[0].page_num));
                          }
                          setTab("verified");
                        }}
                        className="rounded-lg border border-blue-200 bg-blue-50 px-2.5 py-1 font-medium text-blue-700 hover:bg-blue-100"
                      >
                        Manual Verified Q&A →
                      </button>
                    </div>
                  </div>

                  {/* AI-Triggered Remediation Proposal awaiting Human Verification */}
                  {log.feedback?.proposal && (() => {
                    const prop = log.feedback.proposal;
                    const draft = proposalDrafts[prop.id] || {
                      answer: prop.suggested_answer || "",
                      mustContain: (prop.suggested_eval?.must_contain || []).join(", "),
                    };
                    return (
                      <div className="mt-2 rounded-xl border border-violet-200 bg-violet-50/70 p-3.5 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 font-semibold text-violet-950">
                            <Sparkles className="h-4 w-4 text-violet-600" />
                            <span>AI Suggested Correction & Auto-Eval</span>
                          </div>
                          <span
                            className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${
                              prop.status === "pending_review"
                                ? "bg-amber-100 text-amber-800"
                                : prop.status === "approved"
                                  ? "bg-emerald-100 text-emerald-800"
                                  : prop.status === "generating"
                                    ? "bg-violet-200 text-violet-800 animate-pulse"
                                    : "bg-slate-200 text-slate-600"
                            }`}
                          >
                            {prop.status === "pending_review"
                              ? "Awaiting Human Verification"
                              : prop.status === "approved"
                                ? `Approved by ${prop.reviewed_by || "admin"}`
                                : prop.status === "generating"
                                  ? "AI analyzing & drafting fix..."
                                  : prop.status}
                          </span>
                        </div>

                        {prop.diagnosis && (
                          <div className="rounded-lg bg-white/80 px-3 py-2 text-slate-700 border border-violet-100">
                            <span className="font-semibold text-slate-900">Diagnosis: </span>
                            {prop.diagnosis}
                          </div>
                        )}

                        {prop.status === "pending_review" && (
                          <>
                            <div>
                              <label className="block text-[11px] font-semibold text-slate-700 mb-1">
                                Proposed Corrected Answer (review or edit before approving):
                              </label>
                              <textarea
                                rows={4}
                                value={draft.answer}
                                onChange={(e) =>
                                  setProposalDrafts((prev) => ({
                                    ...prev,
                                    [prop.id]: { ...draft, answer: e.target.value },
                                  }))
                                }
                                className="w-full rounded-lg border border-violet-200 bg-white p-2.5 text-xs text-slate-900"
                              />
                            </div>

                            <div className="grid gap-2 sm:grid-cols-2">
                              <div className="rounded-lg bg-white/80 px-3 py-2 border border-violet-100">
                                <div className="text-[11px] font-semibold text-slate-700">
                                  Auto-Linked Source Citation
                                </div>
                                <div className="text-slate-600 mt-0.5">
                                  {prop.source_filename
                                    ? `${prop.source_filename} · Page ${prop.source_page_num || 1}`
                                    : prop.suggested_eval?.expect_abstain
                                      ? "Out-of-scope (Abstention Eval)"
                                      : "None"}
                                </div>
                              </div>
                              <div>
                                <label className="block text-[11px] font-semibold text-slate-700 mb-1">
                                  Auto-Generated Eval Assertions (comma-separated must_contain):
                                </label>
                                <input
                                  type="text"
                                  value={draft.mustContain}
                                  onChange={(e) =>
                                    setProposalDrafts((prev) => ({
                                      ...prev,
                                      [prop.id]: { ...draft, mustContain: e.target.value },
                                    }))
                                  }
                                  placeholder="e.g. $3,400, 20%, 60 visits"
                                  className="w-full rounded-lg border border-violet-200 bg-white px-2.5 py-1.5 text-xs"
                                />
                              </div>
                            </div>

                            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                              <button
                                type="button"
                                disabled={busyProposalId === prop.id}
                                onClick={async () => {
                                  setBusyProposalId(prop.id);
                                  try {
                                    await apiFetch(
                                      `/api/v1/admin/feedback/${prop.feedback_id}/suggest-fix`,
                                      { method: "POST", admin: true }
                                    );
                                    setProposalDrafts((prev) => {
                                      const next = { ...prev };
                                      delete next[prop.id];
                                      return next;
                                    });
                                    if (wsId) await loadWorkspaceData(wsId);
                                  } finally {
                                    setBusyProposalId(null);
                                  }
                                }}
                                className="rounded-lg border border-violet-300 bg-white px-2.5 py-1.5 font-medium text-violet-700 hover:bg-violet-50"
                              >
                                Re-generate
                              </button>
                              <button
                                type="button"
                                disabled={busyProposalId === prop.id}
                                onClick={async () => {
                                  setBusyProposalId(prop.id);
                                  try {
                                    await apiFetch(`/api/v1/admin/remediations/${prop.id}/reject`, {
                                      method: "POST",
                                      admin: true,
                                    });
                                    if (wsId) await loadWorkspaceData(wsId);
                                  } finally {
                                    setBusyProposalId(null);
                                  }
                                }}
                                className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-medium text-slate-600 hover:bg-slate-100"
                              >
                                Reject
                              </button>
                              <button
                                type="button"
                                disabled={busyProposalId === prop.id}
                                onClick={async () => {
                                  setBusyProposalId(prop.id);
                                  try {
                                    const mustContainList = draft.mustContain
                                      .split(",")
                                      .map((s) => s.trim())
                                      .filter(Boolean);
                                    await apiFetch(
                                      `/api/v1/admin/remediations/${prop.id}/approve`,
                                      {
                                        method: "POST",
                                        admin: true,
                                        body: JSON.stringify({
                                          final_answer: draft.answer,
                                          eval_override: { must_contain: mustContainList },
                                          add_verified_qa: true,
                                          add_eval_case: true,
                                        }),
                                      }
                                    );
                                    if (wsId) await loadWorkspaceData(wsId);
                                  } finally {
                                    setBusyProposalId(null);
                                  }
                                }}
                                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                              >
                                <CheckCircle2 className="h-3.5 w-3.5" />
                                Verify, Apply Fix & Add Eval
                              </button>
                            </div>
                          </>
                        )}
                      </div>
                    );
                  })()}
                </div>
              ))}
              {qaLogs.length === 0 && (
                <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-xs text-slate-400">
                  No Q&A logs matching this filter yet.
                </div>
              )}
            </div>
          </div>
        )}

        {/* TAB 3: Verified Q&A Overrides */}
        {tab === "verified" && (
          <div className="grid gap-6 md:grid-cols-2">
            <form
              onSubmit={createVerifiedQA}
              className="rounded-xl border border-slate-200 bg-white p-5 space-y-3"
            >
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                Add Admin-Verified Answer
              </div>
              <p className="text-xs text-slate-500">
                When an employee asks a matching question, KA Bot returns this verified answer immediately with its linked PDF citation.
              </p>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Question</label>
                <input
                  type="text"
                  required
                  value={vqaQuestion}
                  onChange={(e) => setVqaQuestion(e.target.value)}
                  placeholder="e.g., What is the overall deductible?"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  Authoritative Answer
                </label>
                <textarea
                  rows={4}
                  required
                  value={vqaAnswer}
                  onChange={(e) => setVqaAnswer(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
              </div>
              <div className="grid grid-cols-3 gap-2">
                <div className="col-span-2">
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    Source PDF (optional)
                  </label>
                  <select
                    value={vqaDocId}
                    onChange={(e) => setVqaDocId(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 px-2 py-2 text-xs"
                  >
                    <option value="">None</option>
                    {docs.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.filename}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">Page #</label>
                  <input
                    type="number"
                    min={1}
                    value={vqaPage}
                    onChange={(e) => setVqaPage(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 px-2 py-2 text-xs"
                  />
                </div>
              </div>
              <button
                type="submit"
                className="rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
              >
                Save Verified Q&A
              </button>
            </form>

            <div className="space-y-3">
              {verifiedQAs.map((qa) => (
                <div
                  key={qa.id}
                  className="rounded-xl border border-slate-200 bg-white p-4 text-xs space-y-1.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="font-semibold text-slate-900">{qa.question}</div>
                    <button
                      type="button"
                      onClick={async () => {
                        await apiFetch(`/api/v1/admin/verified-qas/${qa.id}`, {
                          method: "DELETE",
                          admin: true,
                        });
                        if (wsId) loadWorkspaceData(wsId);
                      }}
                      className="text-rose-600 hover:underline"
                    >
                      Delete
                    </button>
                  </div>
                  <div className="text-slate-700 whitespace-pre-wrap">{qa.answer}</div>
                  {qa.source_filename && (
                    <div className="text-[11px] text-blue-700">
                      Citation: {qa.source_filename} · Page {qa.source_page_num || 1}
                    </div>
                  )}
                </div>
              ))}
              {verifiedQAs.length === 0 && (
                <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-xs text-slate-400">
                  No verified Q&As yet.
                </div>
              )}
            </div>
          </div>
        )}

        {/* TAB 4: Golden Evals */}
        {tab === "evals" && wsId && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4">
              <div>
                <div className="text-sm font-semibold text-slate-900">
                  Workspace Golden Evaluation Suite
                </div>
                <p className="text-xs text-slate-500 mt-0.5">
                  Automatically populated whenever you approve an AI fix from a downvoted question. Run anytime to verify zero regressions.
                </p>
              </div>
              <button
                type="button"
                disabled={runningEvals || evalCases.length === 0}
                onClick={async () => {
                  setRunningEvals(true);
                  try {
                    const summary = await apiFetch<any>(
                      `/api/v1/admin/workspaces/${wsId}/eval-cases/run`,
                      { method: "POST", admin: true }
                    );
                    setEvalSummary(summary);
                    await loadWorkspaceData(wsId);
                  } finally {
                    setRunningEvals(false);
                  }
                }}
                className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                {runningEvals ? "Running Evals..." : `Run All Evals (${evalCases.length})`}
              </button>
            </div>

            {evalSummary && (
              <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-900">
                Last run: <strong>{evalSummary.passed}/{evalSummary.total} passed</strong>
                {evalSummary.pass_rate !== null ? ` (${evalSummary.pass_rate}%)` : ""}
              </div>
            )}

            <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">
              <table className="w-full text-left text-xs">
                <thead className="bg-slate-50 text-slate-500 uppercase">
                  <tr>
                    <th className="px-4 py-3">Question</th>
                    <th className="px-4 py-3">Expected Source & Facts</th>
                    <th className="px-4 py-3">Last Run</th>
                    <th className="px-4 py-3 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {evalCases.map((ev) => (
                    <tr key={ev.id} className="hover:bg-slate-50">
                      <td className="px-4 py-3 font-medium text-slate-900 max-w-sm">
                        {ev.question}
                      </td>
                      <td className="px-4 py-3 text-slate-600 space-y-0.5">
                        {ev.expect_abstain ? (
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px]">
                            Expect Abstention
                          </span>
                        ) : (
                          <>
                            {ev.expected_pdf && (
                              <div className="text-[11px] text-blue-700">
                                {ev.expected_pdf}
                                {ev.expected_pages.length > 0
                                  ? ` (p.${ev.expected_pages.join(", ")})`
                                  : ""}
                              </div>
                            )}
                            {ev.must_contain.length > 0 && (
                              <div className="text-[11px] text-slate-500">
                                Must contain: {ev.must_contain.join(", ")}
                              </div>
                            )}
                          </>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {ev.last_status ? (
                          <div>
                            <span
                              className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                                ev.last_status === "pass"
                                  ? "bg-emerald-100 text-emerald-700"
                                  : "bg-rose-100 text-rose-700"
                              }`}
                            >
                              {ev.last_status.toUpperCase()}
                            </span>
                            {ev.last_details && ev.last_status === "fail" && (
                              <div className="mt-0.5 text-[11px] text-rose-600">
                                {ev.last_details}
                              </div>
                            )}
                          </div>
                        ) : (
                          <span className="text-slate-400">Not run yet</span>
                        )}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <button
                          type="button"
                          onClick={async () => {
                            await apiFetch(`/api/v1/admin/eval-cases/${ev.id}`, {
                              method: "DELETE",
                              admin: true,
                            });
                            await loadWorkspaceData(wsId);
                          }}
                          className="text-rose-600 hover:underline"
                        >
                          Delete
                        </button>
                      </td>
                    </tr>
                  ))}
                  {evalCases.length === 0 && (
                    <tr>
                      <td colSpan={4} className="px-4 py-8 text-center text-slate-400">
                        No Golden Eval cases yet. Downvote an answer in Chat, then approve the AI Suggested Fix in Q&A Review to add your first regression test automatically!
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* TAB 5: Embed & Branding */}
        {tab === "embed" && activeWs && (
          <div className="grid gap-6 md:grid-cols-2">
            <form
              onSubmit={saveEmbedSettings}
              className="rounded-xl border border-slate-200 bg-white p-5 space-y-3"
            >
              <div className="text-sm font-semibold text-slate-900">Bot Branding & Origins</div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">Bot Name</label>
                <input
                  type="text"
                  value={botName}
                  onChange={(e) => setBotName(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  Greeting Message
                </label>
                <textarea
                  rows={2}
                  value={greeting}
                  onChange={(e) => setGreeting(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
              </div>
              <div className="flex items-center gap-3">
                <div>
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    Brand Color
                  </label>
                  <input
                    type="color"
                    value={primaryColor}
                    onChange={(e) => setPrimaryColor(e.target.value)}
                    className="h-9 w-16 rounded border border-slate-300"
                  />
                </div>
                <div className="flex-1">
                  <label className="block text-xs font-medium text-slate-700 mb-1">
                    Allowed Embed Origins (comma-separated)
                  </label>
                  <input
                    type="text"
                    value={allowedOrigins}
                    onChange={(e) => setAllowedOrigins(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                </div>
              </div>
              <div>
                <label className="block text-xs font-medium text-slate-700 mb-1">
                  Custom System Prompt Override (optional)
                </label>
                <textarea
                  rows={3}
                  value={systemPromptOverride}
                  onChange={(e) => setSystemPromptOverride(e.target.value)}
                  placeholder="Leave blank to use KA Bot's default document-agnostic grounded prompt..."
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                />
              </div>
              <button
                type="submit"
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700"
              >
                Save Settings
              </button>
            </form>

            <div className="space-y-4">
              <div className="rounded-xl border border-slate-200 bg-white p-5 space-y-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <Code2 className="h-4 w-4 text-blue-600" />
                Integrate Into Any Web App
              </div>

              <div>
                <div className="mb-1 flex items-center justify-between text-xs font-medium text-slate-700">
                  <span>Option 1: Floating Chat Widget (1-line Shadow DOM)</span>
                  <button
                    type="button"
                    onClick={() => copyText("widget", widgetSnippet)}
                    className="inline-flex items-center gap-1 text-blue-600"
                  >
                    {copied === "widget" ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    Copy
                  </button>
                </div>
                <pre className="overflow-x-auto rounded-lg bg-slate-900 p-3 text-[11px] text-emerald-300">
                  {widgetSnippet}
                </pre>
              </div>

              <div>
                <div className="mb-1 flex items-center justify-between text-xs font-medium text-slate-700">
                  <span>Option 2: Inline Iframe Embed</span>
                  <button
                    type="button"
                    onClick={() => copyText("iframe", iframeSnippet)}
                    className="inline-flex items-center gap-1 text-blue-600"
                  >
                    {copied === "iframe" ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    Copy
                  </button>
                </div>
                <pre className="overflow-x-auto rounded-lg bg-slate-900 p-3 text-[11px] text-sky-300">
                  {iframeSnippet}
                </pre>
              </div>

              <div>
                <div className="mb-1 text-xs font-medium text-slate-700">
                  Option 3: Standalone Employee Chat URL
                </div>
                <code className="block rounded-lg bg-slate-100 p-2.5 text-xs text-slate-800 break-all">
                  {`${origin}/chat?key=${activeWs.embed_key}`}
                </code>
              </div>
            </div>

              <form
                onSubmit={handleChangePassword}
                className="rounded-xl border border-slate-200 bg-white p-5 space-y-3"
              >
                <div className="text-sm font-semibold text-slate-900">Change Admin Password</div>
                <div className="grid gap-2 sm:grid-cols-2">
                  <input
                    type="password"
                    required
                    placeholder="Current password"
                    value={curPw}
                    onChange={(e) => setCurPw(e.target.value)}
                    className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                  <input
                    type="password"
                    required
                    minLength={8}
                    placeholder="New password (min 8 chars)"
                    value={newPw}
                    onChange={(e) => setNewPw(e.target.value)}
                    className="rounded-lg border border-slate-300 px-3 py-2 text-xs"
                  />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <button
                    type="submit"
                    className="rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-slate-800"
                  >
                    Update Password
                  </button>
                  {pwStatus && <span className="text-xs text-slate-600">{pwStatus}</span>}
                </div>
              </form>
            </div>
          </div>
        )}
      </div>

      {/* Parse Inspector Modal */}
      {inspectDoc && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          onClick={() => setInspectDoc(null)}
        >
          <div
            className="flex h-[88vh] w-full max-w-5xl flex-col rounded-2xl bg-white shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3">
              <div>
                <div className="text-sm font-bold text-slate-900">
                  Parse Inspector: {inspectDoc.filename}
                </div>
                <div className="text-xs text-slate-500">
                  Edit any misparsed text/table chunk inline, or re-parse with different DPI / TableNet settings.
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => reparseDocument(inspectDoc.id, 300, "auto")}
                  className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-medium hover:bg-slate-100"
                >
                  Re-parse @ 300 DPI
                </button>
                <button
                  type="button"
                  onClick={() => reparseDocument(inspectDoc.id, 250, "none")}
                  className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-medium hover:bg-slate-100"
                >
                  Re-parse (Heuristic Tables)
                </button>
                <button
                  type="button"
                  onClick={() => setInspectDoc(null)}
                  className="rounded-lg bg-slate-900 px-3 py-1 text-xs font-semibold text-white"
                >
                  Close
                </button>
              </div>
            </div>

            {inspectDoc.parse_warnings && inspectDoc.parse_warnings.length > 0 && (
              <div className="border-b border-amber-200 bg-amber-50 px-5 py-2.5 text-xs text-amber-900">
                <div className="font-semibold">Parse Audit Warnings (Review Recommended):</div>
                <ul className="mt-1 list-disc pl-5 space-y-0.5">
                  {inspectDoc.parse_warnings.map((w: string, idx: number) => (
                    <li key={idx}>{w}</li>
                  ))}
                </ul>
              </div>
            )}

            <div className="grid flex-1 grid-cols-1 gap-4 overflow-y-auto p-5 md:grid-cols-2">
              <div className="space-y-3">
                <div className="text-xs font-semibold uppercase text-slate-500">
                  PDF Page Previews
                </div>
                {(inspectDoc.pages || []).map((pg: any) => (
                  <div key={pg.page_num} className="rounded-lg border border-slate-200 p-2">
                    <div className="mb-1 flex justify-between text-[11px] text-slate-500">
                      <span>Page {pg.page_num}</span>
                      <span>{pg.needs_ocr ? "OCRia-nano-1 OCR" : "Native PDF text"}</span>
                    </div>
                    <AuthorizedImage
                      src={pg.page_image_url}
                      alt={`Page ${pg.page_num}`}
                      className="w-full rounded border border-slate-100"
                    />
                  </div>
                ))}
              </div>

              <div className="space-y-3">
                <div className="text-xs font-semibold uppercase text-slate-500">
                  Indexed Chunks ({(inspectDoc.chunks || []).length})
                </div>
                {(inspectDoc.chunks || []).map((ch: any) => (
                  <div
                    key={ch.id}
                    className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-2"
                  >
                    <div className="flex items-center justify-between text-[11px] text-slate-500">
                      <span>
                        Page {ch.page_num} · {ch.block_type}
                        {ch.is_admin_edited ? " · Edited by admin" : ""}
                      </span>
                      {editingChunkId !== ch.id && (
                        <button
                          type="button"
                          onClick={() => {
                            setEditingChunkId(ch.id);
                            setEditingChunkText(ch.content);
                          }}
                          className="font-medium text-blue-600 hover:underline"
                        >
                          Edit Chunk
                        </button>
                      )}
                    </div>
                    {editingChunkId === ch.id ? (
                      <div className="space-y-2">
                        <textarea
                          rows={6}
                          value={editingChunkText}
                          onChange={(e) => setEditingChunkText(e.target.value)}
                          className="w-full rounded border border-blue-300 bg-white p-2 font-mono text-xs"
                        />
                        <div className="flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setEditingChunkId(null)}
                            className="rounded px-2 py-1 text-slate-600"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            onClick={() => saveChunkEdit(ch.id)}
                            className="rounded bg-blue-600 px-3 py-1 font-semibold text-white"
                          >
                            Save & Re-Index
                          </button>
                        </div>
                      </div>
                    ) : (
                      <pre className="whitespace-pre-wrap font-sans text-xs text-slate-800">
                        {ch.content}
                      </pre>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
