import React, { useEffect, useRef, useState } from "react";
import {
  Send,
  ThumbsUp,
  ThumbsDown,
  FileText,
  Sparkles,
  RotateCcw,
  Settings,
  ExternalLink,
} from "lucide-react";
import { apiFetch, streamChat, type Citation, type Workspace } from "../lib/api";
import { MarkdownView } from "../components/MarkdownView";
import { CitationDrawer } from "../components/CitationDrawer";

interface ChatMsg {
  id?: number;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  confidence?: string;
  provider_used?: string;
  vote?: number | null;
}

interface Props {
  embedMode?: boolean;
}

export const ChatPage: React.FC<Props> = ({ embedMode = false }) => {
  const params = new URLSearchParams(window.location.search);
  const botKey = params.get("key") || params.get("bot_key");
  const workspaceSlug = params.get("workspace");

  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [activeCitation, setActiveCitation] = useState<Citation | null>(null);
  const [downvoteTarget, setDownvoteTarget] = useState<number | null>(null);
  const [downvoteReason, setDownvoteReason] = useState("Incorrect information");
  const [downvoteComment, setDownvoteComment] = useState("");
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const stickToBottomRef = useRef(true);
  const abortRef = useRef<AbortController | null>(null);

  const scrollToBottomIfPinned = () => {
    const el = scrollContainerRef.current;
    if (!el || !stickToBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  };

  const handleScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickToBottomRef.current = distanceFromBottom < 100;
  };

  useEffect(() => {
    const qs = botKey
      ? `?bot_key=${encodeURIComponent(botKey)}`
      : workspaceSlug
        ? `?workspace_slug=${encodeURIComponent(workspaceSlug)}`
        : "";
    apiFetch<Workspace>(`/api/v1/workspaces/public${qs}`)
      .then((ws) => {
        setWorkspace(ws);
        setMessages([{ role: "assistant", content: ws.greeting }]);
      })
      .catch(() => {
        setMessages([
          {
            role: "assistant",
            content: "Unable to load workspace configuration. Please check your bot key.",
          },
        ]);
      });
  }, [botKey, workspaceSlug]);

  useEffect(() => {
    const raf = requestAnimationFrame(scrollToBottomIfPinned);
    return () => cancelAnimationFrame(raf);
  }, [messages.length, loading]);

  const sendMessage = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const q = input.trim();
    if (!q || loading || !workspace) return;

    stickToBottomRef.current = true;
    setInput("");
    setLoading(true);
    setMessages((prev) => [
      ...prev,
      { role: "user", content: q },
      { role: "assistant", content: "", citations: [] },
    ]);

    let pendingTokens = "";
    let flushTimer: number | null = null;

    const flushTokens = () => {
      if (!pendingTokens) return;
      const chunk = pendingTokens;
      pendingTokens = "";
      setMessages((prev) => {
        const next = [...prev];
        const last = next[next.length - 1];
        if (last && last.role === "assistant") {
          next[next.length - 1] = { ...last, content: last.content + chunk };
        }
        return next;
      });
      requestAnimationFrame(scrollToBottomIfPinned);
    };

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamChat(
        workspace.embed_key,
        {
          question: q,
          session_token: sessionToken,
          channel: embedMode ? "embed" : "standalone",
        },
        {
          onToken: (tok) => {
            if (controller.signal.aborted) return;
            pendingTokens += tok;
            if (flushTimer === null) {
              flushTimer = window.setTimeout(() => {
                flushTimer = null;
                flushTokens();
              }, 75);
            }
          },
          onDone: (payload) => {
            if (flushTimer !== null) {
              window.clearTimeout(flushTimer);
              flushTimer = null;
            }
            if (controller.signal.aborted) return;
            const remaining = pendingTokens;
            pendingTokens = "";
            setSessionToken(payload.session_token);
            setMessages((prev) => {
              const next = [...prev];
              const last = next[next.length - 1];
              if (last && last.role === "assistant") {
                next[next.length - 1] = {
                  ...last,
                  content: last.content + remaining,
                  id: payload.message_id,
                  citations: payload.citations,
                  confidence: payload.confidence,
                  provider_used: payload.provider_used,
                };
              }
              return next;
            });
            requestAnimationFrame(scrollToBottomIfPinned);
          },
        },
        controller.signal
      );
    } catch (err: any) {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
      }
      if (controller.signal.aborted || err?.name === "AbortError") {
        return;
      }
      setMessages((prev) => {
        const next = [...prev];
        next[next.length - 1] = {
          role: "assistant",
          content: `Sorry, an error occurred: ${err.message || "Request failed"}`,
        };
        return next;
      });
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setLoading(false);
      }
    }
  };

  const submitVote = async (
    messageId: number,
    vote: 1 | -1,
    reason?: string,
    comment?: string
  ) => {
    if (!workspace) return;
    await apiFetch(`/api/v1/feedback?bot_key=${encodeURIComponent(workspace.embed_key)}`, {
      method: "POST",
      body: JSON.stringify({
        message_id: messageId,
        vote,
        session_token: sessionToken,
        reason,
        comment,
      }),
    });
    setMessages((prev) =>
      prev.map((m) => (m.id === messageId ? { ...m, vote } : m))
    );
    setDownvoteTarget(null);
    setDownvoteComment("");
  };

  const resetChat = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setLoading(false);
    setSessionToken(null);
    setMessages(workspace ? [{ role: "assistant", content: workspace.greeting }] : []);
  };

  const brandColor = workspace?.primary_color || "#2563eb";

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-50">
      <header
        className="flex shrink-0 items-center justify-between px-4 py-3 text-white shadow-sm"
        style={{ backgroundColor: brandColor }}
      >
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-white/20">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold">
              {workspace?.bot_name || "KA Assistant"}
            </div>
            <div className="text-xs text-white/80">
              {workspace
                ? `${workspace.active_document_count} Knowledge Article${
                    workspace.active_document_count === 1 ? "" : "s"
                  } indexed`
                : "Connecting..."}
            </div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={resetChat}
            className="rounded-lg bg-white/15 px-2.5 py-1.5 text-xs font-medium hover:bg-white/25 flex items-center gap-1"
            title="New conversation"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            New
          </button>
          {!embedMode && (
            <a
              href="/admin"
              className="rounded-lg bg-white/15 px-2.5 py-1.5 text-xs font-medium hover:bg-white/25 flex items-center gap-1"
            >
              <Settings className="h-3.5 w-3.5" />
              Admin
            </a>
          )}
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-4xl flex-1 flex-col overflow-hidden">
        <div
          ref={scrollContainerRef}
          onScroll={handleScroll}
          className="flex-1 overflow-y-auto px-4 py-5 space-y-4"
        >
          {messages.map((msg, idx) => (
            <div
              key={idx}
              className={`flex ${
                msg.role === "user" ? "justify-end" : "justify-start"
              }`}
            >
              <div
                className={`max-w-[88%] rounded-2xl px-4 py-3 shadow-sm ${
                  msg.role === "user"
                    ? "text-white"
                    : "border border-slate-200 bg-white text-slate-800"
                }`}
                style={
                  msg.role === "user" ? { backgroundColor: brandColor } : undefined
                }
              >
                {msg.role === "user" ? (
                  <p className="text-sm whitespace-pre-wrap">{msg.content}</p>
                ) : (
                  <>
                    {msg.content ? (
                      <MarkdownView
                        content={msg.content}
                        onCitationClick={(refNum) => {
                          const found = msg.citations?.find((c) => c.ref === refNum);
                          if (found) setActiveCitation(found);
                        }}
                      />
                    ) : (
                      <span className="text-xs text-slate-400 animate-pulse">
                        Searching Knowledge Articles...
                      </span>
                    )}

                    {msg.citations && msg.citations.length > 0 && (() => {
                      // Group citations by document and deduplicate repeated pages (e.g. two chunks on p.11)
                      const grouped = new Map<
                        number,
                        {
                          document_id: number;
                          filename: string;
                          firstDocUrl?: string;
                          pages: Map<number, Citation>;
                        }
                      >();
                      for (const cit of msg.citations) {
                        let entry = grouped.get(cit.document_id);
                        if (!entry) {
                          entry = {
                            document_id: cit.document_id,
                            filename: cit.filename,
                            firstDocUrl: cit.document_url,
                            pages: new Map(),
                          };
                          grouped.set(cit.document_id, entry);
                        }
                        if (!entry.pages.has(cit.page_num)) {
                          entry.pages.set(cit.page_num, cit);
                        }
                      }
                      const docGroups = Array.from(grouped.values());

                      return (
                        <div className="mt-3 border-t border-slate-100 pt-2.5">
                          <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                            Sources — click a page to preview highlight or open PDF
                          </div>
                          <div className="space-y-1.5">
                            {docGroups.map((group) => {
                              const uniquePages = Array.from(group.pages.values()).sort(
                                (a, b) => a.page_num - b.page_num
                              );
                              return (
                                <div
                                  key={group.document_id}
                                  className="flex flex-wrap items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs"
                                >
                                  <FileText className="h-3.5 w-3.5 shrink-0 text-blue-600" />
                                  <span className="font-medium text-slate-800 truncate max-w-[260px] sm:max-w-md">
                                    {group.filename}
                                  </span>
                                  <div className="flex flex-wrap items-center gap-1 ml-1">
                                    {uniquePages.map((cit) => (
                                      <button
                                        key={cit.page_num}
                                        type="button"
                                        onClick={() => setActiveCitation(cit)}
                                        className="rounded-md border border-blue-200 bg-blue-50 px-2 py-0.5 text-[11px] font-semibold text-blue-700 hover:bg-blue-100 transition"
                                        title={`Preview highlighted page ${cit.page_num}`}
                                      >
                                        p.{cit.page_num}
                                      </button>
                                    ))}
                                  </div>
                                  {group.firstDocUrl && (
                                    <a
                                      href={group.firstDocUrl}
                                      target="_blank"
                                      rel="noreferrer"
                                      className="ml-auto inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium text-blue-600 hover:bg-blue-100 transition"
                                      title={`Open ${group.filename}`}
                                    >
                                      Open PDF
                                      <ExternalLink className="h-3 w-3" />
                                    </a>
                                  )}
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      );
                    })()}

                    {msg.id && (
                      <div className="mt-2.5 flex items-center justify-between border-t border-slate-100 pt-2">
                        <div className="flex items-center gap-2">
                          {msg.confidence && (
                            <span
                              className={`inline-flex rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                                msg.confidence === "verified"
                                  ? "bg-emerald-100 text-emerald-800"
                                  : msg.confidence === "high"
                                    ? "bg-emerald-50 text-emerald-700"
                                    : msg.confidence === "medium"
                                      ? "bg-amber-50 text-amber-700"
                                      : "bg-rose-50 text-rose-700"
                              }`}
                            >
                              {msg.confidence === "verified"
                                ? "Admin Verified"
                                : msg.confidence === "high"
                                  ? "High confidence"
                                  : msg.confidence === "medium"
                                    ? "Medium confidence"
                                    : "Low confidence — verify with HR"}
                            </span>
                          )}
                          <span className="text-[11px] text-slate-400">
                            {msg.provider_used === "verified_qa"
                              ? ""
                              : msg.provider_used || ""}
                          </span>
                        </div>
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            onClick={() => submitVote(msg.id!, 1)}
                            className={`rounded-md p-1.5 transition ${
                              msg.vote === 1
                                ? "bg-emerald-100 text-emerald-700"
                                : "text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                            }`}
                            title="Helpful answer"
                          >
                            <ThumbsUp className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => setDownvoteTarget(msg.id!)}
                            className={`rounded-md p-1.5 transition ${
                              msg.vote === -1
                                ? "bg-rose-100 text-rose-700"
                                : "text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                            }`}
                            title="Report an issue"
                          >
                            <ThumbsDown className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </div>
                    )}

                    {downvoteTarget === msg.id && (
                      <div className="mt-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs space-y-2">
                        <div className="font-semibold text-rose-900">
                          Help us improve this answer
                        </div>
                        <select
                          value={downvoteReason}
                          onChange={(e) => setDownvoteReason(e.target.value)}
                          className="w-full rounded border border-rose-200 bg-white px-2 py-1 text-xs"
                        >
                          <option>Incorrect information</option>
                          <option>Missing detail</option>
                          <option>Outdated document</option>
                          <option>Wrong citation / table read error</option>
                        </select>
                        <input
                          type="text"
                          placeholder="Optional note for the admin..."
                          value={downvoteComment}
                          onChange={(e) => setDownvoteComment(e.target.value)}
                          className="w-full rounded border border-rose-200 bg-white px-2 py-1 text-xs"
                        />
                        <div className="flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setDownvoteTarget(null)}
                            className="rounded px-2 py-1 text-slate-600 hover:bg-white"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            onClick={() =>
                              submitVote(msg.id!, -1, downvoteReason, downvoteComment)
                            }
                            className="rounded bg-rose-600 px-2.5 py-1 font-medium text-white hover:bg-rose-700"
                          >
                            Submit Feedback
                          </button>
                        </div>
                      </div>
                    )}
                  </>
                )}
              </div>
            </div>
          ))}
        </div>

        <form
          onSubmit={sendMessage}
          className="shrink-0 border-t border-slate-200 bg-white px-4 py-3"
        >
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask a question about any uploaded PDF..."
              disabled={loading || !workspace}
              className="flex-1 rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20 disabled:bg-slate-100"
            />
            <button
              type="submit"
              disabled={loading || !input.trim() || !workspace}
              className="inline-flex items-center gap-1.5 rounded-xl px-4 py-2.5 text-sm font-semibold text-white shadow-sm disabled:opacity-50"
              style={{ backgroundColor: brandColor }}
            >
              <Send className="h-4 w-4" />
              Send
            </button>
          </div>
        </form>
      </main>

      <CitationDrawer
        citation={activeCitation}
        onClose={() => setActiveCitation(null)}
      />
    </div>
  );
};
