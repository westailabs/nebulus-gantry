import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Settings } from '../Settings';
import { useAuthStore } from '../../stores/authStore';
import { personaApi, preferencesApi, modelsApi } from '../../services/api';
import type { Persona } from '../../types/api';

vi.mock('../../services/api', () => ({
  modelsApi: { getActive: vi.fn() },
  authApi: { changePassword: vi.fn() },
  personaApi: { list: vi.fn() },
  preferencesApi: { get: vi.fn(), update: vi.fn() },
}));

const member = {
  id: 2,
  email: 'user@example.com',
  display_name: 'Sam',
  role: 'user' as const,
};

const personas: Persona[] = [
  {
    id: 1,
    user_id: null,
    name: 'Dealership Analyst',
    description: 'Dealer',
    system_prompt: 'Dealer prompt',
    temperature: 0.3,
    model_id: null,
    is_default: true,
    is_system: true,
    created_at: '2026-01-01',
  },
  {
    id: 2,
    user_id: null,
    name: 'General Assistant',
    description: 'General',
    system_prompt: 'General prompt',
    temperature: 0.7,
    model_id: null,
    is_default: false,
    is_system: true,
    created_at: '2026-01-02',
  },
  {
    id: 3,
    user_id: 2,
    name: 'My Helper',
    description: null,
    system_prompt: 'Mine',
    temperature: 0.7,
    model_id: null,
    is_default: false,
    is_system: false,
    created_at: '2026-01-03',
  },
];

function renderSettings() {
  return render(
    <MemoryRouter>
      <Settings />
    </MemoryRouter>,
  );
}

describe('Settings default persona', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: member, isLoading: false, error: null });
    vi.mocked(modelsApi.getActive).mockResolvedValue({ model: null });
    vi.mocked(personaApi.list).mockResolvedValue(personas);
    vi.mocked(preferencesApi.get).mockResolvedValue({ default_persona_id: null });
    vi.mocked(preferencesApi.update).mockResolvedValue({ default_persona_id: 2 });
  });

  it('shows Default persona as the first settings section and lists visible personas', async () => {
    renderSettings();
    const heading = await screen.findByRole('heading', { name: 'Default persona' });
    const profile = screen.getByRole('heading', { name: 'Profile' });
    expect(heading.compareDocumentPosition(profile) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    const select = await screen.findByLabelText('Agent for new chats');
    expect(select).toHaveDisplayValue('System default (Dealership Analyst)');
    expect(screen.getByRole('option', { name: 'General Assistant' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'My Helper (yours)' })).toBeInTheDocument();
  });

  it('saves the chosen persona for new chats', async () => {
    const user = userEvent.setup();
    renderSettings();
    const select = await screen.findByLabelText('Agent for new chats');
    await user.selectOptions(select, '2');
    await waitFor(() => {
      expect(preferencesApi.update).toHaveBeenCalledWith({ default_persona_id: 2 });
    });
  });

  it('loads a previously saved default persona', async () => {
    vi.mocked(preferencesApi.get).mockResolvedValue({ default_persona_id: 2 });
    renderSettings();
    const select = await screen.findByLabelText('Agent for new chats');
    expect(select).toHaveDisplayValue('General Assistant');
  });
});
