import { useCallback, useEffect, useState } from 'react';
import { adminApi } from '../../services/api';
import type { ChatToolsSettings } from '../../types/api';

export function ChatToolsTab() {
  const [settings, setSettings] = useState<ChatToolsSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      setError(null);
      setSettings(await adminApi.getChatTools());
    } catch (err) {
      setError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const saveEnabled = async (enabled: boolean) => {
    setSaving(true);
    try {
      setSettings(await adminApi.updateChatTools({ enabled }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const toggleInstanceTool = async (name: string) => {
    if (!settings) return;
    const next = settings.instance_allowlist.includes(name)
      ? settings.instance_allowlist.filter((item) => item !== name)
      : [...settings.instance_allowlist, name];
    setSaving(true);
    try {
      setSettings(await adminApi.updateChatTools({ instance_allowlist: next }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const togglePersonaTool = async (personaId: number, name: string, current: string[]) => {
    const next = current.includes(name)
      ? current.filter((item) => item !== name)
      : [...current, name];
    setSaving(true);
    try {
      setSettings(await adminApi.updatePersonaChatTools(personaId, next));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const clearPersona = async (personaId: number) => {
    setSaving(true);
    try {
      setSettings(await adminApi.updatePersonaChatTools(personaId, []));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  if (!settings && !error) {
    return <div className="text-n-muted py-8">Loading chat tools...</div>;
  }

  return (
    <div>
      <h3 className="text-lg font-medium text-n-text">Chat tools</h3>
      <p className="text-sm text-n-muted mt-1 mb-4">
        Native tool calling stays off until you enable it. The saved flag lives in
        the app database, so a restart does not turn tools back on.
      </p>
      {error && (
        <div className="mb-4 p-3 text-sm text-red-300 bg-red-900/30 border border-red-800 rounded-lg">
          {error}
        </div>
      )}
      {settings && (
        <>
          <label className="flex items-center gap-2 text-sm text-n-text mb-4">
            <input
              type="checkbox"
              checked={settings.enabled}
              disabled={saving}
              onChange={(event) => saveEnabled(event.target.checked)}
            />
            Enable chat tools ({settings.setting_name})
          </label>
          <div className="mb-6">
            <h4 className="text-sm font-medium text-n-text mb-2">Instance allowlist</h4>
            <div className="flex flex-wrap gap-3">
              {settings.available_tools.map((name) => (
                <label key={name} className="flex items-center gap-2 text-sm text-n-text">
                  <input
                    type="checkbox"
                    checked={settings.instance_allowlist.includes(name)}
                    disabled={saving}
                    onChange={() => toggleInstanceTool(name)}
                  />
                  {name}
                </label>
              ))}
            </div>
          </div>
          <div>
            <h4 className="text-sm font-medium text-n-text mb-2">Persona allowlists</h4>
            <p className="text-xs text-n-muted mb-3">
              An empty persona list means instance defaults, not every tool.
            </p>
            <div className="space-y-3">
              {settings.personas.map((persona) => (
                <div key={persona.persona_id} className="border border-n-border rounded-lg p-3">
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm text-n-text">
                      {persona.name}
                      {persona.is_system ? ' (system)' : ''}
                    </span>
                    <button
                      type="button"
                      className="text-xs text-n-muted hover:text-n-text"
                      disabled={saving}
                      onClick={() => clearPersona(persona.persona_id)}
                    >
                      Use instance defaults
                    </button>
                  </div>
                  <div className="flex flex-wrap gap-3">
                    {settings.available_tools.map((name) => (
                      <label key={name} className="flex items-center gap-2 text-sm text-n-text">
                        <input
                          type="checkbox"
                          checked={persona.allowlist.includes(name)}
                          disabled={saving}
                          onChange={() =>
                            togglePersonaTool(persona.persona_id, name, persona.allowlist)
                          }
                        />
                        {name}
                      </label>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
