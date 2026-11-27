import React from "react";
import { X, FileText, ExternalLink } from "lucide-react";
import type { Citation } from "../lib/api";

interface Props {
  citation: Citation | null;
  onClose: () => void;
}

export const CitationDrawer: React.FC<Props> = ({ citation, onClose }) => {
  if (!citation) return null;

  const bbox = citation.bbox;
  const w = citation.page_width || 612;
  const h = citation.page_height || 792;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40" onClick={onClose}>
      <div
        className="flex h-full w-full max-w-xl flex-col bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
          <div className="flex items-center gap-2 min-w-0">
            <FileText className="h-5 w-5 shrink-0 text-blue-600" />
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold text-slate-900">
                [{citation.ref}] {citation.filename}
              </div>
              <div className="text-xs text-slate-500">
                Page {citation.page_num}
                {citation.section_heading ? ` · ${citation.section_heading}` : ""}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {citation.document_url && (
              <a
                href={citation.document_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-blue-700 transition"
              >
                Open PDF (p.{citation.page_num})
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            )}
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">
              Cited Excerpt
            </div>
            <pre className="whitespace-pre-wrap font-sans text-xs text-slate-800 leading-relaxed">
              {citation.snippet}
            </pre>
          </div>

          <div>
            <div className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">
              Source PDF Page Preview
              {bbox ? " (Highlighted region)" : ""}
            </div>
            <div className="relative overflow-hidden rounded-lg border border-slate-200 bg-slate-100">
              <img
                src={citation.page_image_url}
                alt={`${citation.filename} page ${citation.page_num}`}
                className="block w-full h-auto"
              />
              {bbox && (
                <div
                  className="pointer-events-none absolute border-2 border-amber-500 bg-amber-300/25 rounded-sm"
                  style={{
                    left: `${Math.max(0, (bbox.x / w) * 100)}%`,
                    top: `${Math.max(0, (bbox.y / h) * 100)}%`,
                    width: `${Math.min(100, (bbox.width / w) * 100)}%`,
                    height: `${Math.min(100, (bbox.height / h) * 100)}%`,
                  }}
                />
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
