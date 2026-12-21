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
    });
  });

  it('renders task prompt and create button', async () => {
    render(<Tasks />);
    expect(screen.getByRole('heading', { name: 'Tasks' })).toBeInTheDocument();
    expect(screen.getByTestId('mock-adapter-banner')).toHaveTextContent(
      /MOCK_ADAPTER_ACTIVE/,
    );
    expect(screen.getByLabelText(/new task prompt/i)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: /create & plan/i }),
    ).toBeDisabled();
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
      loadTasks: async () => undefined,
    });
    render(<Tasks />);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^deny$/i })).toBeEnabled();
    });
  });
});
