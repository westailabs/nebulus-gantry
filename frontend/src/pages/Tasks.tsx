import { useEffect, useState } from 'react';
import { useTaskStore } from '../stores/taskStore';

export function Tasks() {
  const {
    tasks,
    selected,
    preview,
    loading,
    error,
    confirmApprove,
    auditIncomplete,
    loadTasks,
    selectTask,
    createTask,
    runPlan,
    denyPreview,
    setConfirmApprove,
    approvePreview,
    clearError,
  } = useTaskStore();
  const [prompt, setPrompt] = useState('');
  const [mockActive, setMockActive] = useState(false);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const res = await fetch('/api/health');
        if (!res.ok) return;
        const data = (await res.json()) as { mock_adapter?: boolean };
        if (!cancelled) setMockActive(Boolean(data.mock_adapter));
      } catch {
        // Health optional for the banner.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const onCreate = async () => {
    if (!prompt.trim()) return;
    clearError();
    try {
      const task = await createTask(prompt.trim());
      setPrompt('');
      await runPlan(task.task_id);
    } catch {
      // error stored in store
    }
  };

  // Decidable while the preview is 'created' or 'approved'. The backend preview
  // states are created, approved, denied and consumed, so the two allowed states
  // already exclude 'denied' and 'consumed'.
  const canDecide =
    preview &&
    (preview.state === 'created' || preview.state === 'approved');

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 text-gray-100">
      <h1 className="text-xl font-semibold tracking-wide">Tasks</h1>
      <p className="mt-1 text-sm text-gray-400">
        Plan with the runner, review the frozen diff, then deny or approve.
        Approve requires a separate confirmation step. Admin only.
      </p>

      {mockActive && (
        <div
          className="mt-3 rounded border border-amber-700/50 bg-amber-950/30 px-3 py-2 text-sm text-amber-100"
          role="status"
          data-testid="mock-adapter-banner"
        >
          <strong>MOCK_ADAPTER_ACTIVE</strong> — runner is using the mock
          adapter. Set <code className="text-amber-50">GANTRY_RUNNER_ADAPTER=grok</code>{" "}
          for the Grok CLI or <code className="text-amber-50">local</code> for the
          local coding agent. Mock requires{" "}
          <code className="text-amber-50">GANTRY_ENV=dev|test|local</code>.
        </div>
      )}

      {error && (
        <div
          className="mt-4 rounded border border-red-700/60 bg-red-950/40 px-3 py-2 text-sm text-red-200"
          role="alert"
        >
          {error}
        </div>
      )}

      {auditIncomplete && (
        <div
          className="mt-4 rounded border border-amber-700/60 bg-amber-950/40 px-3 py-2 text-sm text-amber-100"
          role="status"
          data-testid="audit-incomplete-warning"
        >
          Apply succeeded, but the audit trail could not be finalized
          (audit incomplete). Check admin audit logs.
        </div>
      )}

      <section className="mt-6">
        <label htmlFor="task-prompt" className="block text-sm text-gray-300">
          New task prompt
        </label>
        <textarea
          id="task-prompt"
          className="mt-1 w-full rounded border border-gray-600 bg-gray-800 px-3 py-2 text-sm text-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
          rows={3}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="Describe the change for the runner to plan…"
        />
        <button
          type="button"
          className="mt-2 rounded bg-blue-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-600 disabled:opacity-50"
          disabled={loading || !prompt.trim()}
          onClick={() => void onCreate()}
        >
          Create &amp; plan
        </button>
      </section>

      <div className="mt-8 grid gap-6 md:grid-cols-2">
        <section>
          <h2 className="text-sm font-medium uppercase tracking-wider text-gray-400">
            Task list
          </h2>
          <ul className="mt-2 space-y-1">
            {tasks.length === 0 && (
              <li className="text-sm text-gray-500">No tasks yet.</li>
            )}
            {tasks.map((t) => (
              <li key={t.task_id}>
                <button
                  type="button"
                  className={`w-full rounded px-2 py-1.5 text-left text-sm transition-colors ${
                    selected?.task_id === t.task_id
                      ? 'bg-gray-700 text-gray-100'
                      : 'text-gray-300 hover:bg-gray-800'
                  }`}
                  onClick={() => void selectTask(t.task_id)}
                >
                  <span className="font-mono text-xs text-gray-500">
                    {t.task_id.slice(0, 8)}
                  </span>{' '}
                  <span className="text-gray-400">[{t.status}]</span>{' '}
                  {t.prompt.slice(0, 60)}
                  {t.prompt.length > 60 ? '…' : ''}
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h2 className="text-sm font-medium uppercase tracking-wider text-gray-400">
            Plan &amp; preview
          </h2>
          {!selected && (
            <p className="mt-2 text-sm text-gray-500">Select or create a task.</p>
          )}
          {selected && (
            <div className="mt-2 space-y-3">
              <div className="text-sm">
                <div className="text-gray-400">Status: {selected.status}</div>
                <div className="mt-1 whitespace-pre-wrap text-gray-200">
                  {selected.plan_summary || selected.prompt}
                </div>
              </div>

              {selected.plan_steps && selected.plan_steps.length > 0 && (
                <ol className="list-decimal space-y-1 pl-5 text-sm text-gray-300">
                  {selected.plan_steps.map((s) => (
                    <li key={s.id}>
                      <span className="font-medium">{s.action}</span>
                      {s.summary ? ` — ${s.summary}` : ''}
                    </li>
                  ))}
                </ol>
              )}

              {(preview?.payload?.diff || selected.diff) && (
                <div>
                  <h3 className="text-xs font-medium uppercase tracking-wider text-gray-500">
                    Frozen diff
                  </h3>
                  <pre className="mt-1 max-h-64 overflow-auto rounded border border-gray-700 bg-gray-950 p-2 text-xs text-green-200/90">
                    {String(preview?.payload?.diff || selected.diff || '')}
                  </pre>
                  {preview && (
                    <p className="mt-1 font-mono text-xs text-gray-500">
                      preview {preview.preview_id.slice(0, 8)}… · {preview.state} ·
                      hash {preview.content_hash.slice(0, 12)}…
                    </p>
                  )}
                  {preview?.payload?.superseded && (
                    <p
                      className="mt-2 rounded border border-amber-700/60 bg-amber-950/40 px-3 py-2 text-sm text-amber-100"
                      role="status"
                      data-testid="superseded-preview"
                    >
                      This preview was superseded by a later plan.
                    </p>
                  )}
                  {(preview?.payload?.removed_secrets?.length ?? 0) > 0 && (
                    <div
                      className="mt-2 rounded border border-amber-700/60 bg-amber-950/40 px-3 py-2 text-sm text-amber-100"
                      role="status"
                      data-testid="removed-secret-warning"
                    >
                      {preview?.payload?.removed_secrets?.map((notice) => (
                        <p key={notice}>{notice}</p>
                      ))}
                    </div>
                  )}
                  {(preview?.payload?.secret_warnings?.length ?? 0) > 0 && (
                    <div
                      className="mt-2 rounded border border-amber-700/60 bg-amber-950/40 px-3 py-2 text-sm text-amber-100"
                      role="status"
                      data-testid="secret-warning"
                    >
                      {preview?.payload?.secret_warnings?.join(' ')}
                    </div>
                  )}
                  {(preview?.payload?.sensitive_paths?.length ?? 0) > 0 && (
                    <div
                      className="mt-2 rounded border border-amber-700/60 bg-amber-950/40 px-3 py-2 text-sm text-amber-100"
                      role="status"
                      data-testid="sensitive-paths-warning"
                    >
                      This diff touches files that can change tests, CI, or git
                      hooks:{' '}
                      {preview?.payload?.sensitive_paths?.join(', ')}. Review
                      those paths before approving.
                    </div>
                  )}
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="rounded border border-gray-600 px-3 py-1.5 text-sm text-gray-200 hover:bg-gray-800 disabled:opacity-50"
                  disabled={loading || !selected}
                  onClick={() => void runPlan(selected.task_id)}
                >
                  Re-run plan
                </button>
                <button
                  type="button"
                  className="rounded border border-red-800/80 px-3 py-1.5 text-sm text-red-200 hover:bg-red-950/50 disabled:opacity-50"
                  disabled={loading || !canDecide || preview?.state !== 'created'}
                  onClick={() => void denyPreview()}
                >
                  Deny
                </button>
              </div>

              {preview?.state === 'created' && (
                <div className="rounded border border-amber-800/50 bg-amber-950/20 p-3">
                  <label className="flex items-start gap-2 text-sm text-amber-100">
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={confirmApprove}
                      onChange={(e) => setConfirmApprove(e.target.checked)}
                      data-testid="confirm-approve"
                    />
                    <span>
                      I reviewed the frozen diff and want to apply it exactly once
                      to the task worktree. (Separate confirm — not the same click
                      as creating the preview.)
                    </span>
                  </label>
                  <button
                    type="button"
                    className="mt-3 rounded bg-emerald-800 px-3 py-1.5 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                    disabled={loading || !confirmApprove}
                    onClick={() => void approvePreview()}
                    data-testid="approve-preview"
                  >
                    Approve &amp; apply
                  </button>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
