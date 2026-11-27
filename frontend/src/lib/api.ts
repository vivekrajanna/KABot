export interface Citation {
  ref: number;
  chunk_id: number | null;
  document_id: number;
  filename: string;
  page_num: number;
  page_width: number;
  page_height: number;
  section_heading: string | null;
  block_type: string;
  snippet: string;
  bbox: { x: number; y: number; width: number; height: number } | null;
  page_image_url: string;
  document_url?: string;
  source_deleted?: boolean;
}

export interface Workspace {
  id: number;
  name: string;
  slug: string;
  bot_name: string;
  greeting: string;
  primary_color: string;
  embed_key: string;
  allowed_origins: string[];
  system_prompt_override?: string | null;
  active_document_count: number;
  llm_provider?: string;
  embed_provider?: string;
}

export interface DocumentItem {
  id: number;
  workspace_id: number;
  batch_id: number | null;
  filename: string;
  tags: string[];
  status: string;
  error_message: string | null;
  page_count: number;
  chunk_count: number | null;
  is_active: boolean;
  parse_config: Record<string, unknown>;
  parse_warnings?: string[];
  needs_review?: boolean;
  parse_duration_ms: number | null;
  created_at: string;
}

export interface BatchItem {
  id: number;
  source_filename: string;
  total_files: number;
  queued_count: number;
  indexed_count: number;
  duplicate_count: number;
  skipped_count: number;
  failed_count: number;
  skipped_files: { file: string; reason: string }[];
  created_at: string;
}

export interface RemediationProposal {
  id: number;
  feedback_id: number;
  message_id: number;
  status: "generating" | "pending_review" | "approved" | "rejected" | "failed";
  diagnosis: string;
  suggested_answer: string;
  source_document_id: number | null;
  source_filename: string | null;
  source_page_num: number | null;
  suggested_eval: {
    question?: string;
    expected_pdf?: string | null;
    expected_pages?: number[];
    must_contain?: string[];
    must_not_contain?: string[];
    expect_abstain?: boolean;
  };
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string;
}

export interface EvalCaseItem {
  id: number;
  workspace_id: number;
  source_proposal_id: number | null;
  case_key: string;
  question: string;
  expected_pdf: string | null;
  expected_pages: number[];
  must_contain: (string | string[])[];
  must_not_contain: string[];
  expect_abstain: boolean;
  last_status: "pass" | "fail" | null;
  last_details: string | null;
  last_run_at: string | null;
  created_at: string;
}

export interface QALogItem {
  message_id: number;
  conversation_id: number;
  channel: string;
  question: string;
  answer: string;
  citations: Citation[];
  retrieved_chunks: {
    chunk_id: number;
    document_id: number;
    page_num: number;
    section_heading: string | null;
    content: string;
  }[];
  provider_used: string | null;
  latency_ms: number | null;
  created_at: string;
  feedback: {
    id: number;
    vote: number;
    reason: string | null;
    comment: string | null;
    resolved: boolean;
    resolution_note: string | null;
    proposal?: RemediationProposal | null;
  } | null;
}

const TOKEN_KEY = "kabot_admin_token";

export function getAdminToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setAdminToken(token: string | null): void {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export async function apiFetch<T = any>(
  path: string,
  options: RequestInit & { admin?: boolean } = {}
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string>),
  };
  if (options.admin) {
    const token = getAdminToken();
    if (token) headers["Authorization"] = `Bearer ${token}`;
  }
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      detail = err.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return resp.json();
}

export async function streamChat(
  botKey: string | null,
  body: {
    question: string;
    session_token?: string | null;
    channel?: string;
    tags?: string[];
  },
  callbacks: {
    onToken: (token: string) => void;
    onDone: (payload: {
      conversation_id: number;
      session_token: string;
      message_id: number;
      citations: Citation[];
      confidence?: string;
      provider_used: string;
      latency_ms: number;
    }) => void;
  },
  signal?: AbortSignal
): Promise<void> {
  const qs = botKey ? `?bot_key=${encodeURIComponent(botKey)}` : "";
  const resp = await fetch(`/api/v1/chat/stream${qs}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });

  if (!resp.ok) {
    if (resp.status === 404 || resp.status === 405 || resp.status === 501) {
      const fallback = await apiFetch<any>(`/api/v1/chat${qs}`, {
        method: "POST",
        body: JSON.stringify(body),
        signal,
      });
      callbacks.onToken(fallback.answer);
      callbacks.onDone(fallback);
      return;
    }
    let detail = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      detail = err.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }

  if (!resp.body) {
    const fallback = await apiFetch<any>(`/api/v1/chat${qs}`, {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    });
    callbacks.onToken(fallback.answer);
    callbacks.onDone(fallback);
    return;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let currentEvent = "message";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";

    for (const rawLine of lines) {
      const line = rawLine.trimEnd();
      if (line.startsWith("event:")) {
        currentEvent = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        const jsonStr = line.slice(5).trim();
        if (!jsonStr) continue;
        try {
          const parsed = JSON.parse(jsonStr);
          if (currentEvent === "token" && parsed.token) {
            callbacks.onToken(parsed.token);
          } else if (currentEvent === "done") {
            callbacks.onDone(parsed);
          }
        } catch {
          // ignore malformed partial frame
        }
      }
    }
  }
}
