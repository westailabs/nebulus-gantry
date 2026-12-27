import { beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import type { Job } from '../../api/orchestratorApi';
import { formatLocalDateTime } from '../../utils/datetime';

const naiveCreated = '2026-12-28T04:48:00';
const naiveCompleted = '2026-12-28T05:15:00';

const job: Job = {
  id: 'job-1',
  workflow: 'build-feature',
  status: 'completed',
  inputs: { goal: 'Ship the timestamp fix' },
  steps: {},
  created_at: naiveCreated,
  completed_at: naiveCompleted,
};

vi.mock('../../stores/orchestratorStore', () => ({
  useOrchestratorStore: () => ({
    jobs: [job],
    activeJobId: job.id,
    templates: [],
    isLoading: false,
    error: null,
    loadTemplates: vi.fn(),
    submitJob: vi.fn(),
    loadJobs: vi.fn(),
    setActiveJob: vi.fn(),
    pollJob: vi.fn(),
    cancelJob: vi.fn(),
  }),
}));

import { OrchestratorPanel } from '../OrchestratorPanel';

beforeAll(() => {
  process.env.TZ = 'America/Chicago';
});

describe('OrchestratorPanel timestamps', () => {
  it('renders naive orchestrator UTC timestamps in the viewer local timezone', () => {
    const createdLocal = formatLocalDateTime(naiveCreated);
    const completedLocal = formatLocalDateTime(naiveCompleted);
    const createdAsLocalClock = new Date(naiveCreated).toLocaleString();

    expect(createdLocal).not.toBe(createdAsLocalClock);

    render(<OrchestratorPanel />);

    expect(screen.getByText(createdLocal)).toBeInTheDocument();
    expect(screen.getByText(`Created: ${createdLocal}`)).toBeInTheDocument();
    expect(screen.getByText(`Completed: ${completedLocal}`)).toBeInTheDocument();
    expect(screen.queryByText(createdAsLocalClock)).not.toBeInTheDocument();
    expect(screen.queryByText(`Created: ${createdAsLocalClock}`)).not.toBeInTheDocument();
  });
});
