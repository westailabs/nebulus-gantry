import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Tasks } from '../Tasks';
import { useTaskStore } from '../../stores/taskStore';

vi.mock('../../services/api', () => ({
  tasksApi: {
    list: vi.fn(async () => ({ tasks: [] })),
    create: vi.fn(),
    get: vi.fn(),
    runPlan: vi.fn(),
    getPreview: vi.fn(),
    denyPreview: vi.fn(),
    approvePreview: vi.fn(),
  },
}));

describe('Tasks page', () => {
  beforeEach(() => {
    useTaskStore.setState({
      tasks: [],
      selected: null,
      preview: null,
      loading: false,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (String(url).includes('/api/health')) {
          return {
            ok: true,
            json: async () => ({ mock_adapter: true }),
          } as Response;
        }
        return { ok: false, json: async () => ({}) } as Response;
      }),
    );
  });

  it('renders task prompt and create button', async () => {
    render(<Tasks />);
    expect(screen.getByRole('heading', { name: 'Tasks' })).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByTestId('mock-adapter-banner')).toHaveTextContent(
        /MOCK_ADAPTER_ACTIVE/,
      );
    });
    expect(screen.getByLabelText(/new task prompt/i)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /create & plan/i }),
    ).toBeDisabled();
  });

  it('hides mock banner when mock adapter is inactive', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ mock_adapter: false }),
      }) as Response),
    );
    render(<Tasks />);
    await waitFor(() => {
      expect(screen.queryByTestId('mock-adapter-banner')).not.toBeInTheDocument();
    });
  });

  it('requires confirm checkbox before approve is enabled', async () => {
    useTaskStore.setState({
      tasks: [
        {
          task_id: 't1',
          prompt: 'add mock file',
          status: 'planned',
          preview_id: 'p1',
          plan_summary: 'Mock plan',
          plan_steps: [{ id: '1', action: 'write', summary: 'GANTRY_MOCK.txt' }],
          diff: '--- /dev/null\n+++ b/GANTRY_MOCK.txt\n',
        },
      ],
      selected: {
        task_id: 't1',
        prompt: 'add mock file',
        status: 'planned',
        preview_id: 'p1',
        plan_summary: 'Mock plan',
        plan_steps: [{ id: '1', action: 'write', summary: 'GANTRY_MOCK.txt' }],
        diff: '--- /dev/null\n+++ b/GANTRY_MOCK.txt\n',
      },
      preview: {
        preview_id: 'p1',
        content_hash: 'abc',
        state: 'created',
        action_type: 'runner.plan_apply',
        expires_at: new Date(Date.now() + 60_000).toISOString(),
        payload: {
          task_id: 't1',
          diff: '--- /dev/null\n+++ b/GANTRY_MOCK.txt\n+hello\n',
        },
      },
      confirmApprove: false,
      loading: false,
      error: null,
    });

    render(<Tasks />);
    const approve = screen.getByTestId('approve-preview');
    expect(approve).toBeDisabled();

    await userEvent.click(screen.getByTestId('confirm-approve'));
    await waitFor(() => {
      expect(screen.getByTestId('approve-preview')).not.toBeDisabled();
    });
  });

  it('shows deny button for created previews', async () => {
    useTaskStore.setState({
      tasks: [],
      selected: {
        task_id: 't1',
        prompt: 'x',
        status: 'planned',
        preview_id: 'p1',
      },
      preview: {
        preview_id: 'p1',
        content_hash: 'h',
        state: 'created',
        action_type: 'runner.plan_apply',
        expires_at: new Date().toISOString(),
        payload: { diff: '+x\n' },
      },
      loading: false,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
      loadTasks: async () => undefined,
    });
    render(<Tasks />);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^deny$/i })).toBeEnabled();
    });
  });

  it('flags conftest, CI workflows, and git hooks in the approval UI', async () => {
    useTaskStore.setState({
      tasks: [],
      selected: {
        task_id: 't1',
        prompt: 'x',
        status: 'planned',
        preview_id: 'p1',
      },
      preview: {
        preview_id: 'p1',
        content_hash: 'h',
        state: 'created',
        action_type: 'runner.plan_apply',
        expires_at: new Date().toISOString(),
        payload: {
          diff: '--- a/conftest.py\n+++ b/conftest.py\n',
          sensitive_paths: ['conftest.py', '.github/workflows/ci.yml', 'hooks/pre-commit'],
        },
      },
      loading: false,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
      loadTasks: async () => undefined,
    });
    render(<Tasks />);
    expect(screen.getByTestId('sensitive-paths-warning')).toHaveTextContent(
      /conftest\.py/,
    );
    expect(screen.getByTestId('sensitive-paths-warning')).toHaveTextContent(
      /\.github\/workflows\/ci\.yml/,
    );
    expect(screen.getByTestId('sensitive-paths-warning')).toHaveTextContent(
      /hooks\/pre-commit/,
    );
  });

  it('shows removed-secret and weaker secret warnings', async () => {
    useTaskStore.setState({
      tasks: [],
      selected: {
        task_id: 't1',
        prompt: 'x',
        status: 'planned',
        preview_id: 'p1',
      },
      preview: {
        preview_id: 'p1',
        content_hash: 'h',
        state: 'created',
        action_type: 'runner.plan_apply',
        expires_at: new Date().toISOString(),
        payload: {
          diff: '+password = "literal"\n',
          removed_secrets: [
            'This change removes a secret at notes.txt:1. It stays in git history, so rotate it. ghp_[REDACTED]',
          ],
          secret_warnings: ['Possible secret on added line app.py:2'],
        },
      },
      loading: false,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
      loadTasks: async () => undefined,
    });
    render(<Tasks />);
    expect(screen.getByTestId('removed-secret-warning')).toHaveTextContent(
      /This change removes a secret at notes\.txt:1/,
    );
    expect(screen.getByTestId('secret-warning')).toHaveTextContent(
      /Possible secret on added line app\.py:2/,
    );
    expect(screen.getByText(/\+password = "literal"/)).toBeInTheDocument();
  });

  it('says when a preview was superseded by a later plan', async () => {
    useTaskStore.setState({
      tasks: [],
      selected: {
        task_id: 't1',
        prompt: 'x',
        status: 'planned',
        preview_id: 'p1',
      },
      preview: {
        preview_id: 'p1',
        content_hash: 'h',
        state: 'created',
        action_type: 'runner.plan_apply',
        expires_at: new Date().toISOString(),
        payload: {
          diff: '+first-plan\n',
          superseded: true,
        },
      },
      loading: false,
      error: null,
      confirmApprove: false,
      auditIncomplete: false,
      loadTasks: async () => undefined,
    });
    render(<Tasks />);
    expect(screen.getByTestId('superseded-preview')).toHaveTextContent(
      /superseded by a later plan/i,
    );
  });

  it('shows audit incomplete warning on apply result', async () => {
    useTaskStore.setState({
      tasks: [],
      selected: {
        task_id: 't1',
        prompt: 'x',
        status: 'applied',
        preview_id: 'p1',
      },
      preview: {
        preview_id: 'p1',
        content_hash: 'h',
        state: 'consumed',
        action_type: 'runner.plan_apply',
        expires_at: new Date().toISOString(),
        payload: { diff: '+x\n' },
      },
      loading: false,
      error: null,
      confirmApprove: false,
      auditIncomplete: true,
      loadTasks: async () => undefined,
    });
    render(<Tasks />);
    expect(screen.getByTestId('audit-incomplete-warning')).toHaveTextContent(
      /audit incomplete/i,
    );
  });
});
