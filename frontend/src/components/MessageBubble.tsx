import { useState } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import type { Citation, Message } from '../types/api';
import { SourceViewer } from './SourceViewer';
import { AuditEntryViewer } from './AuditEntryViewer';
import { useConfigStore } from '../stores/configStore';
import { SOURCE_HREF, linkCitations } from './citationUtils';
import { usePreferencesStore } from '../stores/preferencesStore';
import { ChartBlock } from './ChartBlock';
import { extractChartsFromText } from './chartUtils';
import { formatLocalTime } from '../utils/datetime';

interface MessageBubbleProps {
  message: Message;
  /** Streaming placeholder with a temporary id: it has no saved message or audit entry yet. */
  isUnsaved?: boolean;
}

export function MessageBubble({ message, isUnsaved = false }: MessageBubbleProps) {
  const isUser = message.role === 'user';
  const [openSource, setOpenSource] = useState<Citation | null>(null);
  const [showAudit, setShowAudit] = useState(false);
  // CPA demo mode: every assistant answer links to its logged chat.query entry.
  const demoMode = useConfigStore((state) => state.demoMode);
  // Only once the answer is saved: a temp id would 404 at /api/chat/messages/{id}/audit.
  const showAuditLink = demoMode && !isUser && !isUnsaved;
  const sources = !isUser ? message.sources ?? [] : [];
  const { showTimestamps, showTokenUsage, showGenerationSpeed } = usePreferencesStore();

  const formatTime = (dateStr: string) => formatLocalTime(dateStr);

  const meta = message.meta;
  const hasMetaToShow =
    !isUser && meta && (showTokenUsage || showGenerationSpeed);

  // Compute generation speed (tokens/sec) from metadata
  const tokensPerSec =
    meta?.completion_tokens && meta?.generation_time_ms && meta.generation_time_ms > 0
      ? ((meta.completion_tokens / meta.generation_time_ms) * 1000).toFixed(1)
      : null;

  // Extract charts from assistant messages
  const charts = !isUser ? extractChartsFromText(message.content) : [];

  // Remove chart JSON from the text content to avoid displaying it
  const strippedContent = !isUser && charts.length > 0
    ? message.content.replace(/\{"chart":\s*\{[^}]+\}\}/g, '').trim()
    : message.content;
  const cleanContent = !isUser ? linkCitations(strippedContent, sources) : strippedContent;
  const findSource = (n: number) => sources.find((s) => s.n === n) ?? null;

  return (
    <div
      className={`flex ${isUser ? 'justify-end' : 'justify-start'} group`}
    >
      <div
        className={`max-w-[85%] sm:max-w-[80%] rounded-2xl px-4 py-3 transition-shadow duration-200 ${
          isUser
            ? 'bg-cyan-700 text-white'
            : 'bg-gray-700 text-gray-100'
        }`}
      >
        {/* Message content */}
        {isUser ? (
          <div className="whitespace-pre-wrap break-words text-sm leading-relaxed">
            {message.content}
          </div>
        ) : (
          <div className="prose prose-sm max-w-none break-words [&>*:first-child]:mt-0 [&>*:last-child]:mb-0">
            <Markdown
              remarkPlugins={[remarkGfm]}
              components={{
                pre({ children }) {
                  return (
                    <pre className="bg-gray-900 rounded-lg p-3 overflow-x-auto text-sm text-gray-100">
                      {children}
                    </pre>
                  );
                },
                code({ children, className }) {
                  const isBlock = className?.startsWith('language-');
                  if (isBlock) {
                    return <code className={`${className} text-sm`}>{children}</code>;
                  }
                  return (
                    <code className="bg-gray-600 px-1.5 py-0.5 rounded text-sm">
                      {children}
                    </code>
                  );
                },
                img({ alt }) {
                  const label = typeof alt === 'string' && alt.trim() !== '' ? alt : '[Image]';
                  return <span>{label}</span>;
                },
                a({ href, children }) {
                  if (href?.startsWith(SOURCE_HREF)) {
                    const src = findSource(parseInt(href.slice(SOURCE_HREF.length), 10));
                    return (
                      <a
                        href={href}
                        onClick={(e) => {
                          e.preventDefault();
                          if (src) setOpenSource(src);
                        }}
                        title={src ? `${src.filename} · chunk ${src.chunk_index + 1}` : undefined}
                        className="text-cyan-300 hover:underline no-underline font-medium"
                      >
                        {children}
                      </a>
                    );
                  }
                  return (
                    <a href={href} target="_blank" rel="noopener noreferrer" className="text-blue-400 hover:underline">
                      {children}
                    </a>
                  );
                },
              }}
            >
              {cleanContent}
            </Markdown>

            {/* Structured citations: clickable source chips */}
            {sources.length > 0 && (
              <div className="not-prose mt-3 flex flex-wrap gap-1.5" aria-label="Sources">
                {sources.map((src) => (
                  <button
                    key={src.n}
                    type="button"
                    onClick={() => setOpenSource(src)}
                    className="rounded-md border border-gray-500 bg-gray-800 px-2 py-0.5 text-xs text-gray-200 hover:border-cyan-400 hover:text-cyan-200 transition-colors"
                    title={src.snippet ?? undefined}
                  >
                    [{src.n}] {src.filename} · chunk {src.chunk_index + 1}
                  </button>
                ))}
              </div>
            )}

            {/* Render charts if detected */}
            {charts.length > 0 && (
              <div className="mt-4">
                {charts.map((chart, index) => (
                  <ChartBlock key={index} chartData={chart} />
                ))}
              </div>
            )}
          </div>
        )}

        {/* Footer: timestamp + metadata */}
        <div className="mt-1 flex items-center gap-2 flex-wrap">
          {/* Timestamp — persistent or hover-only based on preference */}
          <span
            className={`text-xs ${
              showTimestamps
                ? isUser ? 'text-blue-200/70' : 'text-gray-500'
                : `opacity-0 group-hover:opacity-100 transition-opacity duration-200 ${
                    isUser ? 'text-blue-200' : 'text-gray-400'
                  }`
            }`}
          >
            {formatTime(message.created_at)}
          </span>

          {showAuditLink && (
            <button
              type="button"
              onClick={() => setShowAudit(true)}
              className="text-xs text-gray-400 hover:text-cyan-200 hover:underline"
              title="Open the audit log entry for this answer"
            >
              View audit entry
            </button>
          )}

          {/* Token usage + speed (AI messages only) */}
          {hasMetaToShow && (
            <span className="text-xs text-gray-500 flex items-center gap-1.5">
              {showTokenUsage && meta.total_tokens != null && meta.total_tokens > 0 && (
                <span title={`Prompt: ${meta.prompt_tokens ?? '?'} | Completion: ${meta.completion_tokens ?? '?'}`}>
                  {meta.total_tokens} tokens
                </span>
              )}
              {showGenerationSpeed && tokensPerSec && (
                <span>
                  {showTokenUsage && meta.total_tokens != null && meta.total_tokens > 0 ? '· ' : ''}
                  {tokensPerSec} tok/s
                </span>
              )}
            </span>
          )}
        </div>
      </div>
      {openSource && <SourceViewer citation={openSource} onClose={() => setOpenSource(null)} />}
      {showAudit && (
        <AuditEntryViewer messageId={message.id} conversationId={message.conversation_id} sources={sources} onClose={() => setShowAudit(false)} />
      )}
    </div>
  );
}
