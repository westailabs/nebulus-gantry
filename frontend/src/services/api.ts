import type {
  User,
  LoginRequest,
  Conversation,
  Message,
  AdminUser,
  CreateUserRequest,
  UpdateUserRequest,
  Service,
  Model,
  ChatToolsSettings,
  SearchResponse,
  Collection,
  Document,
  DocumentSearchResponse,
  CreateCollectionRequest,
  UpdateCollectionRequest,
  DocumentScope,
  Persona,
  CreatePersonaRequest,
  UpdatePersonaRequest,
  UserPreferences,
  UserPreferencesUpdate,
  OverlordDashboard,
  OverlordProjectStatus,
  OverlordGraph,
  OverlordMemoryList,
  OverlordPlan,
  OverlordDispatchResult,
  OverlordProposal,
  OverlordDetection,
  OverlordNotificationStats,
  ActiveDispatch,
  BudgetStatus,
  DispatchRequest,
  DispatchEvent,
  MessageMeta,
  Citation,
  DocumentChunk,
  AuditListResponse,
  AuditFilters,
  UIConfig,
  MessageAuditEntry,
} from '../types/api';
import type { RunnerPreview, RunnerTask } from '../types/tasks';

export type ChatStreamEvent =
  | { type: 'content'; content: string }
  | { type: 'sources'; sources: Citation[] }
  | { type: 'replace'; content: string }
  | { type: 'done'; meta: MessageMeta }
  | { type: 'error'; detail: string };

function auditQuery(filters: AuditFilters = {}): string {
  const params = new URLSearchParams();
  if (filters.action) params.set('action', filters.action);
  if (filters.user_id != null) params.set('user_id', String(filters.user_id));
  if (filters.limit != null) params.set('limit', String(filters.limit));
  if (filters.offset != null) params.set('offset', String(filters.offset));
  const qs = params.toString();
  return qs ? `?${qs}` : '';
}

function getApiUrl(): string {
  return import.meta.env.VITE_API_URL ?? '';
}

async function fetchApi<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const response = await fetch(`${getApiUrl()}${endpoint}`, {
    ...options,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...options.headers,
    },
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: 'Request failed' }));
    throw new Error(error.detail || 'Request failed');
  }

  return response.json();
}

export const configApi = {
  /** Public runtime UI switches (CPA demo mode, firm name). */
  get: () => fetchApi<UIConfig>('/api/config'),
};

export const authApi = {
  login: (data: LoginRequest) =>
    fetchApi<{ message: string }>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  logout: () =>
    fetchApi<{ message: string }>('/api/auth/logout', {
      method: 'POST',
    }),

  me: () => fetchApi<User>('/api/auth/me'),

  changePassword: (currentPassword: string, newPassword: string) =>
    fetchApi<{ message: string }>('/api/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    }),
};

export const chatApi = {
  getConversations: () => fetchApi<Conversation[]>('/api/chat/conversations'),

  getConversation: (id: number) =>
    fetchApi<{ conversation: Conversation; messages: Message[] }>(
      `/api/chat/conversations/${id}`
    ),

  createConversation: () =>
    fetchApi<Conversation>('/api/chat/conversations', {
      method: 'POST',
    }),

  deleteConversation: (id: number) =>
    fetchApi<{ message: string }>(`/api/chat/conversations/${id}`, {
      method: 'DELETE',
    }),

  deleteConversationIfEmpty: (
    id: number,
    snapshot: {
      title: string;
      pinned: boolean;
      persona_id: number | null;
      document_scope: string | null;
      updated_at: string;
    },
  ) =>
    fetchApi<{ deleted: boolean }>(`/api/chat/conversations/${id}/if-empty`, {
      method: 'DELETE',
      body: JSON.stringify(snapshot),
    }),

  search: (query: string) =>
    fetchApi<SearchResponse>(`/api/chat/search?q=${encodeURIComponent(query)}`),

  /** CPA demo mode: the audit row for one of your own assistant answers. */
  getMessageAudit: (messageId: number) =>
    fetchApi<MessageAuditEntry>(`/api/chat/messages/${messageId}/audit`),

  /** CPA demo mode fallback: your own chat.query rows for one thread (older rows lack a message id). */
  getConversationAudit: (conversationId: number) =>
    fetchApi<{ conversation_id: number; entries: MessageAuditEntry[] }>(
      `/api/chat/conversations/${conversationId}/audit`
    ),

  pinConversation: (id: number) =>
    fetchApi<Conversation>(`/api/chat/conversations/${id}/pin`, { method: 'PATCH' }),

  exportConversation: (id: number, format: 'json' | 'pdf') => {
    // Trigger download via browser navigation
    window.location.href = `${getApiUrl()}/api/chat/conversations/${id}/export?format=${format}`;
  },

  sendMessage: async function* (
    conversationId: number,
    content: string,
    model?: string
  ): AsyncGenerator<ChatStreamEvent> {
    const body: Record<string, string> = { content };
    if (model) body.model = model;

    const response = await fetch(
      `${getApiUrl()}/api/chat/conversations/${conversationId}/messages`,
      {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }
    );

    if (!response.ok) {
      throw new Error('Failed to send message');
    }

    const reader = response.body?.getReader();
    if (!reader) throw new Error('No response body');

    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });

        // Parse SSE events from the buffer
        const parts = buffer.split('\n\n');
        buffer = parts.pop() || '';

        for (const block of parts) {
          const trimmed = block.trim();
          if (!trimmed) continue;

          // Check for named event (e.g. "event: done\ndata: {...}")
          const eventMatch = trimmed.match(/^event:\s*(\S+)\ndata:\s*(.*)$/s);
          if (eventMatch) {
            const [, eventName, eventData] = eventMatch;
            if (eventName === 'done') {
              try {
                const meta = JSON.parse(eventData) as MessageMeta;
                yield { type: 'done', meta };
              } catch {
                // Ignore malformed done payload
              }
            } else if (eventName === 'sources') {
              try {
                const sources = JSON.parse(eventData) as Citation[];
                yield { type: 'sources', sources };
              } catch {
                // Ignore malformed sources payload
              }
            } else if (eventName === 'replace') {
              // Server removed leaked model reasoning; replace streamed text.
              try {
                const { content } = JSON.parse(eventData) as { content: string };
                yield { type: 'replace', content };
              } catch {
                // Ignore malformed replace payload
              }
            } else if (eventName === 'error') {
              let detail = 'The reply stopped because the conversation is no longer available.';
              try {
                const payload = JSON.parse(eventData) as { detail?: string };
                if (typeof payload.detail === 'string' && payload.detail.trim() !== '') {
                  detail = payload.detail;
                }
              } catch {
                // Keep the fallback so a bad payload still surfaces an error.
              }
              yield { type: 'error', detail };
            }
            continue;
          }

          // Standard data-only event
          if (trimmed.startsWith('data: ')) {
            const data = trimmed.slice(6);
            try {
              const parsed = JSON.parse(data);
              if (parsed.content) {
                yield { type: 'content', content: parsed.content as string };
              }
            } catch {
              // Backwards compatibility: yield raw text for non-JSON streams
              yield { type: 'content', content: data };
            }
          }
        }
      }
    } finally {
      reader.releaseLock();
    }
  },
};

export const modelsApi = {
  list: () =>
    fetchApi<{ models: Model[] }>('/api/models'),

  getActive: () =>
    fetchApi<{ model: Model | null }>('/api/models/active'),
};

// ─── Documents / Knowledge Vault ─────────────────────────────────────────────

export const documentApi = {
  // Source viewer
  getChunk: (documentId: number, chunkIndex: number) =>
    fetchApi<DocumentChunk>(`/api/documents/${documentId}/chunks/${chunkIndex}`),

  // Collections
  listCollections: () => fetchApi<Collection[]>('/api/documents/collections'),

  createCollection: (data: CreateCollectionRequest) =>
    fetchApi<Collection>('/api/documents/collections', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  getCollection: (id: number) => fetchApi<Collection>(`/api/documents/collections/${id}`),

  updateCollection: (id: number, data: UpdateCollectionRequest) =>
    fetchApi<Collection>(`/api/documents/collections/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),

  deleteCollection: (id: number) =>
    fetchApi<{ message: string }>(`/api/documents/collections/${id}`, {
      method: 'DELETE',
    }),

  // Documents
  listDocuments: (collectionId?: number) => {
    const url = collectionId
      ? `/api/documents?collection_id=${collectionId}`
      : '/api/documents';
    return fetchApi<Document[]>(url);
  },

  getDocument: (id: number) => fetchApi<Document>(`/api/documents/${id}`),

  deleteDocument: (id: number) =>
    fetchApi<{ message: string }>(`/api/documents/${id}`, {
      method: 'DELETE',
    }),

  uploadDocument: async (file: File, collectionId?: number): Promise<Document> => {
    const formData = new FormData();
    formData.append('file', file);
    if (collectionId !== undefined) {
      formData.append('collection_id', collectionId.toString());
    }

    const response = await fetch(`${getApiUrl()}/api/documents/upload`, {
      method: 'POST',
      credentials: 'include',
      body: formData,
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: 'Upload failed' }));
      throw new Error(error.detail || 'Upload failed');
    }

    return response.json();
  },

  search: (query: string, collectionIds?: number[], topK?: number) =>
    fetchApi<DocumentSearchResponse>('/api/documents/search', {
      method: 'POST',
      body: JSON.stringify({
        query,
        collection_ids: collectionIds,
        top_k: topK ?? 5,
      }),
    }),

  // Conversation document scope
  setDocumentScope: (conversationId: number, documentScope: DocumentScope[] | null) =>
    fetchApi<Conversation>(`/api/chat/conversations/${conversationId}/document-scope`, {
      method: 'PATCH',
      body: JSON.stringify({ document_scope: documentScope }),
    }),
};

// ─── Personas ────────────────────────────────────────────────────────────────

export const personaApi = {
  list: () => fetchApi<Persona[]>('/api/personas'),

  get: (id: number) => fetchApi<Persona>(`/api/personas/${id}`),

  create: (data: CreatePersonaRequest) =>
    fetchApi<Persona>('/api/personas', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  update: (id: number, data: UpdatePersonaRequest) =>
    fetchApi<Persona>(`/api/personas/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),

  delete: (id: number) =>
    fetchApi<{ message: string }>(`/api/personas/${id}`, {
      method: 'DELETE',
    }),

  // Conversation persona
  setConversationPersona: (conversationId: number, personaId: number | null) =>
    fetchApi<Conversation>(`/api/chat/conversations/${conversationId}/persona`, {
      method: 'PATCH',
      body: JSON.stringify({ persona_id: personaId }),
    }),
};

// ─── User preferences ────────────────────────────────────────────────────────

export const preferencesApi = {
  get: () => fetchApi<UserPreferences>('/api/preferences'),

  update: (data: UserPreferencesUpdate) =>
    fetchApi<UserPreferences>('/api/preferences', {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
};

// ─── Admin ───────────────────────────────────────────────────────────────────

export const adminApi = {
  // Audit log
  listAuditEvents: (filters: AuditFilters = {}) =>
    fetchApi<AuditListResponse>(`/api/admin/audit${auditQuery(filters)}`),

  auditCsvUrl: (filters: AuditFilters = {}) =>
    `${getApiUrl()}/api/admin/audit/export.csv${auditQuery({ action: filters.action, user_id: filters.user_id })}`,

  // Users
  listUsers: () =>
    fetchApi<{ users: AdminUser[] }>('/api/admin/users'),

  createUser: (data: CreateUserRequest) =>
    fetchApi<{ user: AdminUser; message: string }>('/api/admin/users', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  updateUser: (id: number, data: UpdateUserRequest) =>
    fetchApi<AdminUser>(`/api/admin/users/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),

  deleteUser: (id: number) =>
    fetchApi<{ message: string }>(`/api/admin/users/${id}`, {
      method: 'DELETE',
    }),

  // Services
  listServices: () =>
    fetchApi<{ services: Service[] }>('/api/admin/services'),

  restartService: (name: string) =>
    fetchApi<{ message: string }>(`/api/admin/services/${name}/restart`, {
      method: 'POST',
    }),

  // Models
  listModels: () =>
    fetchApi<{ models: Model[] }>('/api/admin/models'),

  switchModel: (modelId: string) =>
    fetchApi<{ message: string }>('/api/admin/models/switch', {
      method: 'POST',
      body: JSON.stringify({ model_id: modelId }),
    }),

  unloadModel: () =>
    fetchApi<{ message: string }>('/api/admin/models/unload', {
      method: 'POST',
    }),

  // Logs
  streamLogs: (serviceName: string): EventSource => {
    return new EventSource(`${getApiUrl()}/api/admin/logs/${serviceName}`, {
      withCredentials: true,
    });
  },

  // Export
  bulkExport: (userId?: number, dateFrom?: string, dateTo?: string) => {
    const params = new URLSearchParams();
    if (userId !== undefined) params.append('user_id', userId.toString());
    if (dateFrom) params.append('date_from', dateFrom);
    if (dateTo) params.append('date_to', dateTo);
    // Use POST via form submission to handle auth cookie
    const form = document.createElement('form');
    form.method = 'POST';
    form.action = `${getApiUrl()}/api/admin/export/bulk?${params.toString()}`;
    document.body.appendChild(form);
    form.submit();
    document.body.removeChild(form);
  },

  // System Personas (admin only)
  listSystemPersonas: () => fetchApi<Persona[]>('/api/admin/personas'),

  createSystemPersona: (data: CreatePersonaRequest) =>
    fetchApi<Persona>('/api/admin/personas', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  updateSystemPersona: (id: number, data: UpdatePersonaRequest) =>
    fetchApi<Persona>(`/api/admin/personas/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),

  deleteSystemPersona: (id: number) =>
    fetchApi<{ message: string }>(`/api/admin/personas/${id}`, {
      method: 'DELETE',
    }),

  getChatTools: () => fetchApi<ChatToolsSettings>('/api/admin/chat-tools'),

  updateChatTools: (data: { enabled?: boolean; instance_allowlist?: string[] }) =>
    fetchApi<ChatToolsSettings>('/api/admin/chat-tools', {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  updatePersonaChatTools: (personaId: number, allowlist: string[]) =>
    fetchApi<ChatToolsSettings>(`/api/admin/chat-tools/personas/${personaId}`, {
      method: 'PUT',
      body: JSON.stringify({ allowlist }),
    }),
};

// ─── Overlord ─────────────────────────────────────────────────────────────

export const overlordApi = {
  // Tier 1: Dashboard
  getDashboard: () => fetchApi<OverlordDashboard>('/api/overlord/dashboard'),

  scanProject: (project: string) =>
    fetchApi<OverlordProjectStatus>(`/api/overlord/scan/${encodeURIComponent(project)}`),

  getGraph: () => fetchApi<OverlordGraph>('/api/overlord/graph'),

  // Tier 2: Memory
  listMemory: (params?: { query?: string; category?: string; project?: string; limit?: number }) => {
    const searchParams = new URLSearchParams();
    if (params?.query) searchParams.append('query', params.query);
    if (params?.category) searchParams.append('category', params.category);
    if (params?.project) searchParams.append('project', params.project);
    if (params?.limit) searchParams.append('limit', params.limit.toString());
    const qs = searchParams.toString();
    return fetchApi<OverlordMemoryList>(`/api/overlord/memory${qs ? `?${qs}` : ''}`);
  },

  addMemory: (data: { category: string; content: string; project?: string }) =>
    fetchApi<{ id: string; message: string }>('/api/overlord/memory', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  deleteMemory: (id: string) =>
    fetchApi<{ message: string }>(`/api/overlord/memory/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  // Tier 3: Dispatch
  parseTask: (task: string) =>
    fetchApi<OverlordPlan>('/api/overlord/dispatch/parse', {
      method: 'POST',
      body: JSON.stringify({ task }),
    }),

  createDispatchPreview: (task: string) =>
    fetchApi<{
      preview_id: string;
      content_hash: string;
      action_type: string;
      payload: Record<string, unknown>;
      expires_at: string;
      state?: string;
      created_by?: number | null;
      plan?: OverlordPlan;
    }>('/api/overlord/dispatch/preview', {
      method: 'POST',
      body: JSON.stringify({ task }),
    }),

  /** Overlord approve requires an explicit ``confirm: true`` (R2-3); never default it. */
  approvePreview: (previewId: string, contentHash: string | undefined, confirm: true) =>
    fetchApi<{
      preview_id: string;
      content_hash: string;
      state: string;
      action_type: string;
      payload: Record<string, unknown>;
      expires_at: string;
    }>(`/api/overlord/previews/${encodeURIComponent(previewId)}/approve`, {
      method: 'POST',
      body: JSON.stringify({
        ...(contentHash ? { content_hash: contentHash } : {}),
        confirm,
      }),
    }),

  createHaltPreview: (reason = 'halt') =>
    fetchApi<{
      preview_id: string;
      content_hash: string;
      action_type: string;
      payload: Record<string, unknown>;
      expires_at: string;
      state?: string;
    }>('/api/overlord/halt/preview', {
      method: 'POST',
      body: JSON.stringify({ reason }),
    }),

  haltWithPreview: (previewId: string, contentHash?: string) =>
    fetchApi<Record<string, unknown>>('/api/overlord/halt', {
      method: 'POST',
      body: JSON.stringify({
        preview_id: previewId,
        ...(contentHash ? { content_hash: contentHash } : {}),
      }),
    }),

  executeTask: (previewId: string, contentHash?: string) =>
    fetchApi<OverlordDispatchResult>('/api/overlord/dispatch/execute', {
      method: 'POST',
      body: JSON.stringify({
        preview_id: previewId,
        ...(contentHash ? { content_hash: contentHash } : {}),
      }),
    }),

  listProposals: (state?: string) => {
    const qs = state ? `?state=${encodeURIComponent(state)}` : '';
    return fetchApi<{ proposals: OverlordProposal[] }>(`/api/overlord/proposals${qs}`);
  },

  createProposalPreview: (id: string) =>
    fetchApi<{
      preview_id: string;
      content_hash: string;
      action_type: string;
      payload: Record<string, unknown>;
      expires_at: string;
    }>(`/api/overlord/proposals/${encodeURIComponent(id)}/preview`, {
      method: 'POST',
    }),

  approveProposal: (id: string, previewId: string, contentHash?: string) =>
    fetchApi<{ message: string; result?: OverlordDispatchResult }>(
      `/api/overlord/proposals/${encodeURIComponent(id)}/approve`,
      {
        method: 'POST',
        body: JSON.stringify({
          preview_id: previewId,
          ...(contentHash ? { content_hash: contentHash } : {}),
        }),
      }
    ),

  denyProposal: (id: string, reason = '') =>
    fetchApi<{ message: string }>(
      `/api/overlord/proposals/${encodeURIComponent(id)}/deny`,
      { method: 'POST', body: JSON.stringify({ reason }) }
    ),

  // Tier 4: Audit
  getAuditProposals: (state?: string, limit?: number) => {
    const searchParams = new URLSearchParams();
    if (state) searchParams.append('state', state);
    if (limit) searchParams.append('limit', limit.toString());
    const qs = searchParams.toString();
    return fetchApi<{ proposals: OverlordProposal[] }>(`/api/overlord/audit/proposals${qs ? `?${qs}` : ''}`);
  },

  getDetections: () =>
    fetchApi<{ detections: OverlordDetection[] }>('/api/overlord/audit/detections'),

  getNotificationStats: () =>
    fetchApi<OverlordNotificationStats>('/api/overlord/audit/notifications'),

  // Tier 5: Situation Map
  getActiveDispatches: () =>
    fetchApi<{ dispatches: ActiveDispatch[] }>('/api/overlord/dispatch/active'),

  getBudget: () =>
    fetchApi<BudgetStatus>('/api/overlord/budget'),

  /**
   * Emergency halt: create halt preview → explicit approve → execute.
   * Requires ``confirm: true`` from a separate UI confirm step (R2-3).
   */
  haltAll: async (confirm: true) => {
    if (confirm !== true) {
      throw new Error('Halt requires an explicit confirm step');
    }
    const preview = await overlordApi.createHaltPreview('halt');
    const approved = await overlordApi.approvePreview(
      preview.preview_id,
      preview.content_hash,
      true,
    );
    return overlordApi.haltWithPreview(
      approved.preview_id,
      approved.content_hash,
    ) as Promise<{
      message: string;
      tasks_cancelled: number;
      daemon_stopped: boolean;
    }>;
  },
};

// ─── Dispatch ─────────────────────────────────────────────────────────────

export const dispatchApi = {
  /**
   * Send a message through Overlord's dispatch layer.
   * Returns an async generator of DispatchEvent objects via SSE.
   */
  sendMessage: async function* (request: DispatchRequest): AsyncGenerator<DispatchEvent> {
    const response = await fetch(`${getApiUrl()}/api/chat/dispatch`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
    });

    if (!response.ok) {
      throw new Error('Failed to dispatch message');
    }

    const reader = response.body?.getReader();
    if (!reader) throw new Error('No response body');

    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });

        // Parse SSE events from the buffer
        const lines = buffer.split('\n\n');
        buffer = lines.pop() || '';

        for (const block of lines) {
          const line = block.trim();
          if (line.startsWith('data: ')) {
            const data = line.slice(6);
            if (data === '[DONE]') return;
            try {
              yield JSON.parse(data) as DispatchEvent;
            } catch {
              // Skip malformed events
            }
          }
        }
      }
    } finally {
      reader.releaseLock();
    }
  },
};

// ─── Phase 1A runner tasks ────────────────────────────────────────────────

function normalizeTask(raw: Record<string, unknown>): RunnerTask {
  const plan = (raw.plan as Record<string, unknown> | undefined) || {};
  const steps = (plan.steps || raw.plan_steps || []) as RunnerTask['plan_steps'];
  return {
    task_id: String(raw.task_id || raw.id || ''),
    prompt: String(raw.prompt || ''),
    status: (raw.status as RunnerTask['status']) || 'created',
    preview_id: (raw.preview_id as string | null | undefined) ?? null,
    content_hash: (raw.content_hash as string | null | undefined) ?? null,
    plan_summary:
      (plan.summary as string | undefined) ||
      (raw.plan_summary as string | undefined) ||
      null,
    plan_steps: Array.isArray(steps)
      ? steps.map((s, i) =>
          typeof s === 'string'
            ? { id: String(i + 1), action: s }
            : {
                id: String((s as { id?: string }).id || i + 1),
                action: String((s as { action?: string }).action || s),
                summary: (s as { summary?: string }).summary,
              },
        )
      : [],
    diff: (raw.diff as string | null | undefined) ?? null,
    worktree_path: (raw.worktree_path as string | null | undefined) ?? null,
    error: (raw.error as string | null | undefined) ?? null,
    created_at: raw.created_at as string | undefined,
    updated_at: raw.updated_at as string | undefined,
  };
}

export const tasksApi = {
  create: async (prompt: string) => {
    const raw = await fetchApi<Record<string, unknown>>('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ prompt }),
    });
    return normalizeTask(raw);
  },

  get: async (taskId: string) => {
    const raw = await fetchApi<Record<string, unknown>>(
      `/api/tasks/${encodeURIComponent(taskId)}`,
    );
    return normalizeTask(raw);
  },

  list: async () => {
    const data = await fetchApi<{ tasks: Record<string, unknown>[] }>(
      '/api/tasks',
    );
    return { tasks: (data.tasks || []).map((t) => normalizeTask(t)) };
  },

  runPlan: async (taskId: string) => {
    const data = await fetchApi<{
      task: Record<string, unknown>;
      preview: RunnerPreview;
    }>(`/api/tasks/${encodeURIComponent(taskId)}/plan`, {
      method: 'POST',
      body: JSON.stringify({}),
    });
    const task = normalizeTask(data.task);
    task.preview_id = data.preview?.preview_id ?? task.preview_id;
    task.content_hash = data.preview?.content_hash ?? task.content_hash;
    task.diff =
      (data.preview?.payload?.diff as string | undefined) || task.diff;
    const plan = (data.preview?.payload?.plan || {}) as {
      summary?: string;
      steps?: unknown;
    };
    if (plan.summary) {
      task.plan_summary = String(plan.summary);
    } else if (data.preview?.payload?.plan_summary) {
      task.plan_summary = String(data.preview.payload.plan_summary);
    }
    if (Array.isArray(plan.steps)) {
      task.plan_steps = plan.steps.map((s, i) =>
        typeof s === 'string'
          ? { id: String(i + 1), action: s }
          : {
              id: String((s as { id?: string }).id || i + 1),
              action: String((s as { action?: string }).action || s),
              summary: (s as { summary?: string }).summary,
            },
      );
    }
    return task;
  },

  getPreview: (previewId: string) =>
    fetchApi<RunnerPreview>(
      `/api/tasks/previews/${encodeURIComponent(previewId)}`,
    ),

  denyPreview: (previewId: string, contentHash?: string) =>
    fetchApi<RunnerPreview>(
      `/api/tasks/previews/${encodeURIComponent(previewId)}/deny`,
      {
        method: 'POST',
        body: JSON.stringify(
          contentHash ? { content_hash: contentHash } : {},
        ),
      },
    ),

  /** Approve requires an explicit confirm step (R3-4); never auto-approve. */
  approvePreview: async (
    previewId: string,
    contentHash: string,
    confirm: true,
  ) => {
    const data = await fetchApi<{
      task: Record<string, unknown>;
      preview: RunnerPreview;
      result: Record<string, unknown>;
      audit_incomplete?: boolean;
    }>(`/api/tasks/previews/${encodeURIComponent(previewId)}/approve`, {
      method: 'POST',
      body: JSON.stringify({
        content_hash: contentHash,
        confirm,
      }),
    });
    return {
      task: normalizeTask(data.task),
      auditIncomplete: Boolean(data.audit_incomplete),
    };
  },
};
