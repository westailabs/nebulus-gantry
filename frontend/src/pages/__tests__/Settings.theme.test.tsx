import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Settings } from '../Settings';
import { useAuthStore } from '../../stores/authStore';
import { personaApi, preferencesApi, modelsApi } from '../../services/api';
import { THEME_STORAGE_KEY } from '../../theme/themes';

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

function renderSettings() {
  return render(
    <MemoryRouter>
      <Settings />
    </MemoryRouter>,
  );
}

describe('Settings theme picker', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.dataset.theme = 'gantry-dark';
    document.documentElement.classList.add('dark');
    useAuthStore.setState({ user: member, isLoading: false, error: null });
    vi.mocked(modelsApi.getActive).mockResolvedValue({ model: null });
    vi.mocked(personaApi.list).mockResolvedValue([]);
    vi.mocked(preferencesApi.get).mockResolvedValue({ default_persona_id: null, theme: null });
    vi.mocked(preferencesApi.update).mockResolvedValue({ default_persona_id: null, theme: 'nord' });
  });

  it('lists every theme with a preview swatch', async () => {
    renderSettings();
    expect(await screen.findByRole('heading', { name: 'Appearance' })).toBeInTheDocument();
    for (const label of [
      'Gantry Dark',
      'Light',
      'Cyberpunk',
      'Dracula',
      'Nord',
      'Monokai',
      'Solarized Dark',
      'Railscasts',
      'Grok Bot',
    ]) {
      expect(screen.getByRole('button', { name: label })).toBeInTheDocument();
      expect(screen.getByTestId(`theme-swatch-${label}`)).toBeInTheDocument();
    }
  });

  it('applies a theme immediately and stores it locally', async () => {
    const user = userEvent.setup();
    renderSettings();
    await user.click(await screen.findByRole('button', { name: 'Cyberpunk' }));
    expect(document.documentElement.dataset.theme).toBe('cyberpunk');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('cyberpunk');
    await waitFor(() => {
      expect(preferencesApi.update).toHaveBeenCalledWith({ theme: 'cyberpunk' });
    });
  });

  it('restores the stored theme in the picker', async () => {
    localStorage.setItem(THEME_STORAGE_KEY, 'dracula');
    renderSettings();
    const selected = await screen.findByRole('button', { name: 'Dracula' });
    expect(selected).toHaveAttribute('aria-pressed', 'true');
  });

  it('selects Grok Bot from the picker and stores it', async () => {
    const user = userEvent.setup();
    renderSettings();
    await user.click(await screen.findByRole('button', { name: 'Grok Bot' }));
    expect(document.documentElement.dataset.theme).toBe('grok-bot');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('grok-bot');
    await waitFor(() => {
      expect(preferencesApi.update).toHaveBeenCalledWith({ theme: 'grok-bot' });
    });
  });
});
