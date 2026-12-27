import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('../../../services/api', () => ({
  adminApi: {
    listSystemPersonas: vi.fn(),
    createSystemPersona: vi.fn(),
    updateSystemPersona: vi.fn(),
    deleteSystemPersona: vi.fn(),
  },
}));

import { adminApi } from '../../../services/api';
import { PersonasTab } from '../PersonasTab';

const existing = {
  id: 1,
  user_id: null,
  name: 'General Assistant',
  description: 'Helpful',
  system_prompt: 'You are helpful.',
  temperature: 0.7,
  model_id: null,
  is_default: true,
  is_system: true,
  created_at: '2026-12-27T05:00:00Z',
};

describe('PersonasTab prompt file upload', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(adminApi.listSystemPersonas).mockResolvedValue([existing]);
    vi.mocked(adminApi.createSystemPersona).mockResolvedValue({
      ...existing,
      id: 2,
      name: 'Night Owl',
      description: 'Late helper',
      system_prompt: 'Stay concise.',
      temperature: 0.3,
      is_default: false,
    });
  });

  it('loads a markdown file into the system prompt without saving', async () => {
    const user = userEvent.setup();
    render(<PersonasTab />);
    await waitFor(() => expect(screen.getByText('General Assistant')).toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: /new system persona/i }));
    const file = new File(
      ['---\nname: Night Owl\ndescription: Late helper\ntemperature: 0.3\n---\nStay concise.\n'],
      'AGENT.md',
      { type: 'text/markdown' },
    );
    await user.upload(screen.getByLabelText(/upload prompt file/i), file);

    expect(await screen.findByDisplayValue('Stay concise.')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Night Owl')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Late helper')).toBeInTheDocument();
    expect(adminApi.createSystemPersona).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: /^create$/i }));
    await waitFor(() => expect(adminApi.createSystemPersona).toHaveBeenCalledTimes(1));
    expect(adminApi.createSystemPersona).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Night Owl',
        description: 'Late helper',
        system_prompt: 'Stay concise.',
        temperature: 0.3,
      }),
    );
  });

  it('shows an error for a disallowed file type', async () => {
    const user = userEvent.setup({ applyAccept: false });
    render(<PersonasTab />);
    await waitFor(() => expect(screen.getByText('General Assistant')).toBeInTheDocument());
    await user.click(screen.getByRole('button', { name: /new system persona/i }));

    const file = new File(['nope'], 'payload.exe', { type: 'application/octet-stream' });
    await user.upload(screen.getByLabelText(/upload prompt file/i), file);

    expect(await screen.findByText(/only \.md and \.txt/i)).toBeInTheDocument();
    expect(adminApi.createSystemPersona).not.toHaveBeenCalled();
  });

  it('lets the admin edit an uploaded prompt in the edit dialog before update', async () => {
    const user = userEvent.setup();
    vi.mocked(adminApi.updateSystemPersona).mockResolvedValue({
      ...existing,
      system_prompt: 'Edited after upload.',
    });
    render(<PersonasTab />);
    await waitFor(() => expect(screen.getByText('General Assistant')).toBeInTheDocument());

    await user.click(screen.getByTitle('Edit'));
    const file = new File(['Uploaded body'], 'prompt.txt', { type: 'text/plain' });
    await user.upload(screen.getByLabelText(/upload prompt file/i), file);
    const prompt = await screen.findByDisplayValue('Uploaded body');
    await user.clear(prompt);
    await user.type(prompt, 'Edited after upload.');

    expect(adminApi.updateSystemPersona).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: /^update$/i }));
    await waitFor(() => expect(adminApi.updateSystemPersona).toHaveBeenCalledTimes(1));
    expect(adminApi.updateSystemPersona).toHaveBeenCalledWith(
      1,
      expect.objectContaining({ system_prompt: 'Edited after upload.' }),
    );
  });
});
