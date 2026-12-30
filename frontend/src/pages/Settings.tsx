import { useState, useEffect, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuthStore } from '../stores/authStore';
import { modelsApi, authApi, personaApi, preferencesApi } from '../services/api';
import { usePreferencesStore } from '../stores/preferencesStore';
import type { Model, Persona } from '../types/api';
import {
  THEMES,
  applyTheme,
  getStoredThemeId,
  type ThemeId,
} from '../theme/themes';

const APP_VERSION = '2.3.1';

export function Settings() {
  const navigate = useNavigate();
  const user = useAuthStore((state) => state.user);
  const [theme, setTheme] = useState<ThemeId>(getStoredThemeId);
  const [activeModel, setActiveModel] = useState<Model | null>(null);
  const [modelsLoading, setModelsLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    async function fetchActiveModel() {
      try {
        const { model } = await modelsApi.getActive();
        if (!cancelled) {
          setActiveModel(model);
        }
      } catch {
        // Non-critical: model service may be unavailable
      } finally {
        if (!cancelled) setModelsLoading(false);
      }
    }
    fetchActiveModel();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    preferencesApi.get()
      .then((prefs) => {
        if (cancelled || !prefs.theme) return;
        const next = applyTheme(prefs.theme);
        setTheme(next);
      })
      .catch(() => {
        // Local theme stays in place if preferences cannot be loaded.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleThemeChange = (newTheme: ThemeId) => {
    const next = applyTheme(newTheme);
    setTheme(next);
    preferencesApi.update({ theme: next }).catch(() => {
      // localStorage already holds the choice if the account save fails.
    });
  };

  return (
    <div className="min-h-[calc(100vh-57px)] bg-gray-900">
      {/* Page header */}
      <div className="border-b border-gray-700 bg-gray-800/50">
        <div className="max-w-3xl mx-auto px-4 sm:px-6 py-4">
          <div className="flex items-center gap-3">
            <button
              onClick={() => navigate('/')}
              className="p-1.5 text-gray-400 hover:text-gray-200 rounded-lg hover:bg-gray-700 transition-colors duration-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
              title="Back to Chat"
            >
              <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M10 19l-7-7m0 0l7-7m-7 7h18"
                />
              </svg>
            </button>
            <div>
              <h1 className="text-lg sm:text-xl font-semibold text-gray-100">Settings</h1>
              <p className="hidden sm:block text-sm text-gray-400 mt-0.5">
                Manage your preferences
              </p>
            </div>
          </div>
        </div>
      </div>

      {/* Settings sections */}
      <div className="max-w-3xl mx-auto px-4 sm:px-6 py-4 sm:py-6 space-y-4 sm:space-y-6">
        <DefaultPersonaSection />

        {/* Profile Section */}
        <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
          <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
            <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
              <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={1.5}
                  d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z"
                />
              </svg>
              Profile
            </h2>
          </div>
          <div className="px-4 sm:px-6 py-4 space-y-4">
            <div>
              <label className="block text-sm font-medium text-gray-400 mb-1">
                Display Name
              </label>
              <input
                type="text"
                value={user?.display_name || ''}
                readOnly
                className="w-full px-3 py-2 bg-gray-700/50 border border-gray-600 rounded-lg text-gray-200 text-sm focus:outline-none cursor-default"
              />
              <p className="text-xs text-gray-500 mt-1">
                Contact an admin to change your display name.
              </p>
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-400 mb-1">
                Email
              </label>
              <input
                type="text"
                value={user?.email || ''}
                readOnly
                className="w-full px-3 py-2 bg-gray-700/50 border border-gray-600 rounded-lg text-gray-300 text-sm focus:outline-none cursor-default"
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-gray-400 mb-1">
                Role
              </label>
              <span className="inline-flex items-center px-2.5 py-1 rounded-md text-xs font-medium bg-gray-700 text-gray-300 border border-gray-600 capitalize">
                {user?.role || 'user'}
              </span>
            </div>
          </div>
        </section>

        {/* Change Password Section */}
        <ChangePasswordForm />

        {/* Appearance Section */}
        <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
          <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
            <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
              <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={1.5}
                  d="M7 21a4 4 0 01-4-4V5a2 2 0 012-2h4a2 2 0 012 2v12a4 4 0 01-4 4zm0 0h12a2 2 0 002-2v-4a2 2 0 00-2-2h-2.343M11 7.343l1.657-1.657a2 2 0 012.828 0l2.829 2.829a2 2 0 010 2.828l-8.486 8.485M7 17h.01"
                />
              </svg>
              Appearance
            </h2>
          </div>
          <div className="px-4 sm:px-6 py-4">
            <div className="mb-3">
              <p className="text-sm font-medium text-gray-200">Theme</p>
              <p className="text-xs text-gray-500 mt-0.5">
                Choose a color scheme. The change applies immediately.
              </p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2" role="group" aria-label="Theme">
              {THEMES.map((preset) => {
                const selected = theme === preset.id;
                return (
                  <button
                    key={preset.id}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => handleThemeChange(preset.id)}
                    className={`flex items-center gap-3 rounded-lg border px-3 py-2 text-left transition-colors duration-200 ${
                      selected
                        ? 'border-blue-500 bg-gray-700/70 text-gray-100'
                        : 'border-gray-600 bg-gray-800/40 text-gray-300 hover:border-gray-500'
                    }`}
                  >
                    <span
                      data-testid={`theme-swatch-${preset.label}`}
                      className="flex h-8 w-12 overflow-hidden rounded border border-gray-600"
                      aria-hidden="true"
                    >
                      <span className="h-full w-1/2" style={{ backgroundColor: preset.preview.bg }} />
                      <span className="flex h-full w-1/2 flex-col">
                        <span className="h-1/2" style={{ backgroundColor: preset.preview.surface }} />
                        <span className="h-1/2" style={{ backgroundColor: preset.preview.accent }} />
                      </span>
                    </span>
                    <span className="text-sm font-medium">{preset.label}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </section>

        {/* Chat Options Section */}
        <ChatOptionsSection />

        {/* Model Section */}
        <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
          <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
            <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
              <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={1.5}
                  d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z"
                />
              </svg>
              Model
            </h2>
          </div>
          <div className="px-4 sm:px-6 py-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-gray-200">Active Model</p>
                <p className="text-xs text-gray-500 mt-0.5">
                  The AI model currently serving responses
                </p>
              </div>
              <div>
                {modelsLoading ? (
                  <span className="text-sm text-gray-500">Loading...</span>
                ) : activeModel ? (
                  <span className="inline-flex items-center px-3 py-1.5 rounded-md text-sm font-medium bg-blue-500/10 text-blue-400 border border-blue-500/20">
                    {activeModel.name}
                  </span>
                ) : (
                  <span className="text-sm text-gray-500">Not available</span>
                )}
              </div>
            </div>
            <p className="text-xs text-gray-500 mt-3">
              Model selection is managed by administrators via the Admin Panel.
            </p>
          </div>
        </section>

        {/* About Section - keep last */}
        <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
          <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
            <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
              <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={1.5}
                  d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
                />
              </svg>
              About
            </h2>
          </div>
          <div className="px-4 sm:px-6 py-4">
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <span className="text-sm text-gray-400">Application</span>
                <span className="text-sm tracking-[0.08em] text-gray-200">NEBULUS GANTRY</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-sm text-gray-400">Version</span>
                <span className="text-sm font-mono text-gray-200">{APP_VERSION}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-sm text-gray-400">Frontend</span>
                <span className="text-sm font-mono text-gray-200">React 19 + Vite 7</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-sm text-gray-400">Backend</span>
                <span className="text-sm font-mono text-gray-200">FastAPI + Python 3.12</span>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

function DefaultPersonaSection() {
  const [personas, setPersonas] = useState<Persona[]>([]);
  const [selectedId, setSelectedId] = useState<string>('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const [available, prefs] = await Promise.all([
          personaApi.list(),
          preferencesApi.get(),
        ]);
        if (cancelled) return;
        setPersonas(available);
        setSelectedId(
          prefs.default_persona_id != null ? String(prefs.default_persona_id) : '',
        );
      } catch (err) {
        if (!cancelled) {
          setError((err as Error).message || 'Could not load personas');
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    return () => {
      cancelled = true;
    };
  }, []);

  const handleChange = async (value: string) => {
    const previous = selectedId;
    setSelectedId(value);
    setSaving(true);
    setError(null);
    try {
      const prefs = await preferencesApi.update({
        default_persona_id: value === '' ? null : Number(value),
      });
      setSelectedId(
        prefs.default_persona_id != null ? String(prefs.default_persona_id) : '',
      );
    } catch (err) {
      setSelectedId(previous);
      setError((err as Error).message || 'Could not save default persona');
    } finally {
      setSaving(false);
    }
  };

  const systemDefault = personas.find((persona) => persona.is_system && persona.is_default);

  return (
    <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
      <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
        <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
          <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={1.5}
              d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z"
            />
          </svg>
          Default persona
        </h2>
      </div>
      <div className="px-4 sm:px-6 py-4 space-y-3">
        <div>
          <label htmlFor="default-persona" className="block text-sm font-medium text-gray-200">
            Agent for new chats
          </label>
          <p className="text-xs text-gray-500 mt-0.5">
            New conversations start with this persona. You can still change it inside a chat.
          </p>
        </div>
        {loading ? (
          <p className="text-sm text-gray-500">Loading...</p>
        ) : (
          <select
            id="default-persona"
            value={selectedId}
            disabled={saving}
            onChange={(event) => handleChange(event.target.value)}
            className="w-full px-3 py-2 bg-gray-700 border border-gray-600 rounded-lg text-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
          >
            <option value="">
              {systemDefault
                ? `System default (${systemDefault.name})`
                : 'System default'}
            </option>
            {personas.map((persona) => (
              <option key={persona.id} value={String(persona.id)}>
                {persona.name}
                {persona.is_system ? '' : ' (yours)'}
              </option>
            ))}
          </select>
        )}
        {saving && <p className="text-xs text-gray-500">Saving...</p>}
        {error && <p className="text-xs text-red-400">{error}</p>}
      </div>
    </section>
  );
}

function ChatOptionsSection() {
  const { showTimestamps, showTokenUsage, showGenerationSpeed, setPreference } =
    usePreferencesStore();

  const toggles: { key: 'showTimestamps' | 'showTokenUsage' | 'showGenerationSpeed'; label: string; description: string; value: boolean }[] = [
    {
      key: 'showTimestamps',
      label: 'Always show timestamps',
      description: 'Display message timestamps without hovering',
      value: showTimestamps,
    },
    {
      key: 'showTokenUsage',
      label: 'Show token usage',
      description: 'Display prompt and completion token counts on AI responses',
      value: showTokenUsage,
    },
    {
      key: 'showGenerationSpeed',
      label: 'Show generation speed',
      description: 'Display tokens per second on AI responses',
      value: showGenerationSpeed,
    },
  ];

  return (
    <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
      <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
        <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
          <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={1.5}
              d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.066 2.573c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.573 1.066c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.066-2.573c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z"
            />
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={1.5}
              d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"
            />
          </svg>
          Chat Options
        </h2>
      </div>
      <div className="px-4 sm:px-6 py-4 space-y-4">
        {toggles.map((toggle) => (
          <div key={toggle.key} className="flex items-center justify-between">
            <div>
              <p className="text-sm font-medium text-gray-200">{toggle.label}</p>
              <p className="text-xs text-gray-500 mt-0.5">{toggle.description}</p>
            </div>
            <button
              role="switch"
              aria-checked={toggle.value}
              onClick={() => setPreference(toggle.key, !toggle.value)}
              className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
                toggle.value ? 'bg-blue-600' : 'bg-gray-600'
              }`}
            >
              <span
                className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
                  toggle.value ? 'translate-x-6' : 'translate-x-1'
                }`}
              />
            </button>
          </div>
        ))}
      </div>
    </section>
  );
}

function ChangePasswordForm() {
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setMessage(null);

    if (newPassword !== confirmPassword) {
      setMessage({ type: 'error', text: 'New passwords do not match' });
      return;
    }
    if (newPassword.length < 6) {
      setMessage({ type: 'error', text: 'New password must be at least 6 characters' });
      return;
    }

    setIsSubmitting(true);
    try {
      await authApi.changePassword(currentPassword, newPassword);
      setMessage({ type: 'success', text: 'Password changed successfully' });
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
    } catch (err) {
      setMessage({ type: 'error', text: (err as Error).message });
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <section className="bg-gray-800/50 border border-gray-700 rounded-lg">
      <div className="px-4 sm:px-6 py-4 border-b border-gray-700">
        <h2 className="text-base font-medium text-gray-100 flex items-center gap-2">
          <svg className="w-5 h-5 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={1.5}
              d="M12 15v2m-6 4h12a2 2 0 002-2v-6a2 2 0 00-2-2H6a2 2 0 00-2 2v6a2 2 0 002 2zm10-10V7a4 4 0 00-8 0v4h8z"
            />
          </svg>
          Change Password
        </h2>
      </div>
      <form onSubmit={handleSubmit} className="px-4 sm:px-6 py-4 space-y-4">
        {message && (
          <div
            className={`p-3 text-sm rounded-lg border ${
              message.type === 'success'
                ? 'text-green-300 bg-green-900/30 border-green-800'
                : 'text-red-300 bg-red-900/30 border-red-800'
            }`}
          >
            {message.text}
          </div>
        )}
        <div>
          <label className="block text-sm font-medium text-gray-400 mb-1">
            Current Password
          </label>
          <input
            type="password"
            required
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            className="w-full px-3 py-2 text-sm text-gray-200 bg-gray-700 border border-gray-600 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent placeholder-gray-500"
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-400 mb-1">
            New Password
          </label>
          <input
            type="password"
            required
            minLength={6}
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            className="w-full px-3 py-2 text-sm text-gray-200 bg-gray-700 border border-gray-600 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent placeholder-gray-500"
            placeholder="Minimum 6 characters"
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-400 mb-1">
            Confirm New Password
          </label>
          <input
            type="password"
            required
            minLength={6}
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            className="w-full px-3 py-2 text-sm text-gray-200 bg-gray-700 border border-gray-600 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent placeholder-gray-500"
          />
        </div>
        <div className="flex justify-end pt-1">
          <button
            type="submit"
            disabled={isSubmitting}
            className="px-4 py-2 text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {isSubmitting ? 'Changing...' : 'Change Password'}
          </button>
        </div>
      </form>
    </section>
  );
}
