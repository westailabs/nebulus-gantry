export interface User {
  id: number;
  email: string;
  display_name: string;
  role: 'user' | 'admin';
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface Conversation {
  id: number;
  title: string;
  pinned: boolean;
  persona_id: number | null;
  persona_name: string | null;
  document_scope: string | null; // JSON string
  created_at: string;
  updated_at: string;
}

export interface Citation {
  n: number;
  document_id: number;
  filename: string;
  chunk_index: number;
  similarity?: number | null;
  snippet?: string | null;
}

export interface DocumentChunk {
  document_id: number;
  filename: string;
  chunk_index: number;
  chunk_count: number;
  text: string;
}

export interface AuditEvent {
  id: number;
  timestamp: string | null;
  user_id: number | null;
  user_email: string | null;
  action: string;
  resource_type: string | null;
  resource_id: number | null;
  doc_ids: number[];
  query_text: string | null;
  detail: Record<string, unknown>;
  ip_address: string | null;
}

/** The chat.query audit row behind one of the caller's own answers (CPA demo mode). */
export interface MessageAuditEntry {
  id: number;
  timestamp: string | null;
  user_id: number | null;
  user_email: string | null;
  action: string;
  resource_type: string | null;
  resource_id: number | null;
  doc_ids: number[];
  query_text: string | null;
  detail: {
    outcome?: string;
    refused?: boolean;
    scoped?: boolean;
    model?: string | null;
    correlation_id?: string;
    message_id?: number | null;
    [key: string]: unknown;
  };
}

export interface AuditListResponse {
  total: number;
  events: AuditEvent[];
}

export interface AuditFilters {
  action?: string;
  user_id?: number;
  limit?: number;
  offset?: number;
}

// Runtime UI config from GET /api/config (instance env; no rebuild needed)
export interface UIConfig {
  demo_mode: boolean;
  demo_firm_name: string;
}

export interface MessageMeta {
  sources?: Citation[];
  refused?: boolean;
  /** Ties the streamed answer to its chat.query audit row. */
  correlation_id?: string;
  generation_time_ms?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  tokens_per_second?: number;
  tokens_estimated?: boolean;
}

export interface Message {
  id: number;
  conversation_id: number;
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  meta?: MessageMeta;
  sources?: Citation[] | null;
}

export interface ApiError {
  detail: string;
}

// Admin types
export interface AdminUser {
  id: number;
  email: string;
  display_name: string;
  role: 'user' | 'admin';
  created_at?: string;
}

export interface CreateUserRequest {
  email: string;
  password: string;
  display_name: string;
  role: 'user' | 'admin';
}

export interface UpdateUserRequest {
  display_name?: string;
  role?: 'user' | 'admin';
  password?: string;
}

export interface Service {
  name: string;
  status: string;
  container_id?: string;
}

export interface Model {
  id: string;
  name: string;
  active: boolean;
}

export interface ChatToolsPersonaAllowlist {
  persona_id: number;
  name: string;
  is_system: boolean;
  allowlist: string[];
}

export interface ChatToolsSettings {
  enabled: boolean;
  setting_name: string;
  env_name: string;
  instance_allowlist: string[];
  available_tools: string[];
  personas: ChatToolsPersonaAllowlist[];
}

// Search types
export interface SearchResult {
  conversation_id: number;
  conversation_title: string;
  message_snippet: string;
  role: 'user' | 'assistant';
  created_at: string;
}

export interface SearchResponse {
  results: SearchResult[];
}

// Knowledge Vault types
export interface Collection {
  id: number;
  name: string;
  description: string | null;
  is_default: boolean;
  document_count: number;
  created_at: string;
}

export interface Document {
  id: number;
  filename: string;
  content_type: string;
  file_size: number;
  chunk_count: number;
  status: 'processing' | 'ready' | 'failed' | 'needs_reupload' | 'reindex_pending';
  error_message: string | null;
  collection_id: number | null;
  created_at: string;
}

export interface DocumentSearchResult {
  document_id: number;
  filename: string;
  chunk_text: string;
  similarity: number;
}

export interface DocumentSearchResponse {
  results: DocumentSearchResult[];
}

// Persona types
export interface Persona {
  id: number;
  user_id: number | null;
  name: string;
  description: string | null;
  system_prompt: string;
  temperature: number;
  model_id: string | null;
  is_default: boolean;
  is_system: boolean;
  created_at: string;
}

export interface CreatePersonaRequest {
  name: string;
  description?: string;
  system_prompt: string;
  temperature?: number;
  model_id?: string;
}

export interface UpdatePersonaRequest {
  name?: string;
  description?: string;
  system_prompt?: string;
  temperature?: number;
  model_id?: string;
}

export interface UserPreferences {
  default_persona_id: number | null;
  theme?: string | null;
}

export interface UserPreferencesUpdate {
  default_persona_id?: number | null;
  theme?: string | null;
}

export interface CreateCollectionRequest {
  name: string;
  description?: string;
}

export interface UpdateCollectionRequest {
  name?: string;
  description?: string;
}

export interface DocumentScope {
  type: 'document' | 'collection';
  id: number;
}

// ── Overlord types ────────────────────────────────────────────────────────

export interface OverlordGitState {
  branch: string;
  clean: boolean;
  ahead: number;
  behind: number;
  last_commit: string;
  last_commit_date: string;
  stale_branches: string[];
}

export interface OverlordTestHealth {
  has_tests: boolean;
  test_command: string | null;
}

export interface OverlordProjectStatus {
  name: string;
  role: string;
  git: OverlordGitState;
  tests: OverlordTestHealth;
  issues: string[];
}

export interface OverlordDaemonStatus {
  running: boolean;
  pid: number | null;
}

export interface OverlordConfigSummary {
  autonomy_levels: Record<string, string>;
  scheduled_tasks: Array<{ name: string; cron: string; enabled: boolean }>;
}

export interface OverlordDashboard {
  projects: OverlordProjectStatus[];
  daemon: OverlordDaemonStatus;
  config: OverlordConfigSummary;
}

export interface OverlordGraph {
  adjacency: Record<string, string[]>;
  ascii: string;
}

export interface OverlordMemoryEntry {
  id: string;
  timestamp: string;
  category: string;
  project: string | null;
  content: string;
  metadata: Record<string, unknown>;
}

export interface OverlordMemoryList {
  entries: OverlordMemoryEntry[];
  count: number;
}

export interface OverlordScope {
  projects: string[];
  branches: string[];
  destructive: boolean;
  reversible: boolean;
  affects_remote: boolean;
  estimated_impact: string;
}

export interface OverlordStep {
  id: string;
  action: string;
  project: string;
  dependencies: string[];
  model_tier: string | null;
  timeout: number;
}

export interface OverlordPlan {
  task: string;
  steps: OverlordStep[];
  scope: OverlordScope;
  estimated_duration: number;
  requires_approval: boolean;
}

export interface OverlordStepResult {
  step_id: string;
  success: boolean;
  output: string;
  error: string | null;
  duration: number;
}

export interface OverlordDispatchResult {
  status: string;
  steps: OverlordStepResult[];
  reason: string;
}

export interface OverlordProposal {
  id: string;
  task: string;
  scope_projects: string[];
  scope_impact: string;
  affects_remote: boolean;
  reason: string;
  state: string;
  created_at: string;
  resolved_at: string | null;
  result_summary: string | null;
}

export interface OverlordDetection {
  detector: string;
  project: string;
  severity: string;
  description: string;
  proposed_action: string;
}

export interface OverlordNotificationStats {
  urgent_count: number;
  buffered_count: number;
  last_digest_time: string | null;
}

// ── Situation Map types ──────────────────────────────────────────────────

export interface ActiveDispatch {
  id: string;
  title: string;
  project: string;
  status: string;
  worker?: string;
  tokens_used?: number;
  token_budget?: number;
}

export interface BudgetStatus {
  tokens_used_today: number;
  token_ceiling: number;
  cost_usd_today: number;
  cost_ceiling_usd: number;
  usage_pct: number;
}

// ── Dispatch Protocol types ──────────────────────────────────────────────

export interface DispatchContext {
  active_project?: string | null;
  trust_level?: string;
  token_budget?: number;
}

export interface DispatchRequest {
  user_message: string;
  conversation_history?: Array<{ role: string; content: string }>;
  context?: DispatchContext;
  role?: string;
}

export interface DispatchEvent {
  type: 'thinking' | 'content' | 'action' | 'result' | 'status' | 'approval_request' | 'error';
  source: string;
  content: string;
  metadata: Record<string, unknown>;
}
