/** Phase 1A runner task / preview types. */

export type TaskStatus =
  | 'created'
  | 'planned'
  | 'denied'
  | 'approved'
  | 'applied'
  | 'failed';

export interface RunnerPlanStep {
  id: string;
  action: string;
  summary?: string;
}

export interface RunnerTask {
  task_id: string;
  prompt: string;
  status: TaskStatus;
  preview_id?: string | null;
  content_hash?: string | null;
  plan_summary?: string | null;
  plan_steps?: RunnerPlanStep[];
  diff?: string | null;
  worktree_path?: string | null;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface RunnerPreview {
  preview_id: string;
  content_hash: string;
  state: string;
  action_type: string;
  expires_at: string;
  payload: {
    task_id?: string;
    diff?: string;
    plan_summary?: string;
    plan_steps?: RunnerPlanStep[];
    plan?: {
      summary?: string;
      steps?: Array<string | RunnerPlanStep>;
      adapter?: string;
    };
    worktree_path?: string;
    sensitive_paths?: string[];
    secret_warnings?: string[];
    removed_secrets?: string[];
    superseded?: boolean;
    [key: string]: unknown;
  };
}
