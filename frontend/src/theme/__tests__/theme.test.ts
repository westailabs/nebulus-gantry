import { beforeEach, describe, expect, it } from 'vitest';
import {
  THEME_STORAGE_KEY,
  THEMES,
  applyTheme,
  getStoredThemeId,
  resolveThemeId,
} from '../themes';
import { contrastRatio } from '../contrast';

describe('theme presets', () => {
  it('exposes the seven named presets with Gantry Dark first', () => {
    expect(THEMES.map((theme) => theme.id)).toEqual([
      'gantry-dark',
      'light',
      'cyberpunk',
      'dracula',
      'nord',
      'monokai',
      'solarized-dark',
    ]);
    expect(THEMES.map((theme) => theme.label)).toEqual([
      'Gantry Dark',
      'Light',
      'Cyberpunk',
      'Dracula',
      'Nord',
      'Monokai',
      'Solarized Dark',
    ]);
  });

  it('defines each theme as a complete token object', () => {
    for (const theme of THEMES) {
      expect(theme.tokens.bg).toMatch(/^#/);
      expect(theme.tokens.surface).toMatch(/^#/);
      expect(theme.tokens.border).toMatch(/^#/);
      expect(theme.tokens.text).toMatch(/^#/);
      expect(theme.tokens.muted).toMatch(/^#/);
      expect(theme.tokens.accent).toMatch(/^#/);
      expect(theme.tokens.accentHover).toMatch(/^#/);
      expect(theme.tokens.accentFg).toMatch(/^#/);
      expect(theme.tokens.success).toMatch(/^#/);
      expect(theme.tokens.warning).toMatch(/^#/);
      expect(theme.tokens.danger).toMatch(/^#/);
      expect(theme.tokens.codeBg).toMatch(/^#/);
      expect(theme.tokens.codeText).toMatch(/^#/);
      expect(theme.tokens.scrollbar).toMatch(/^#/);
      expect(theme.tokens.focus).toMatch(/^#/);
      expect(theme.preview.bg).toBe(theme.tokens.bg);
      expect(theme.preview.accent).toBe(theme.tokens.accent);
    }
  });

  it('keeps body and code text at WCAG AA contrast in every theme', () => {
    for (const theme of THEMES) {
      expect(contrastRatio(theme.tokens.text, theme.tokens.bg)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(theme.tokens.text, theme.tokens.surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(theme.tokens.codeText, theme.tokens.codeBg)).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(theme.tokens.accentFg, theme.tokens.accent)).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('theme persistence and application', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-theme');
    document.documentElement.className = '';
    document.documentElement.removeAttribute('style');
  });

  it('defaults to Gantry Dark when nothing is stored', () => {
    expect(getStoredThemeId()).toBe('gantry-dark');
  });

  it('maps the legacy dark and light storage values', () => {
    expect(resolveThemeId('dark')).toBe('gantry-dark');
    expect(resolveThemeId('light')).toBe('light');
    expect(resolveThemeId('nope')).toBe('gantry-dark');
  });

  it('applies a theme instantly and persists it', () => {
    applyTheme('cyberpunk');
    expect(document.documentElement.dataset.theme).toBe('cyberpunk');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('cyberpunk');
    expect(getStoredThemeId()).toBe('cyberpunk');
    expect(document.documentElement.style.getPropertyValue('--n-bg')).toBe(
      THEMES.find((theme) => theme.id === 'cyberpunk')?.tokens.bg,
    );
  });

  it('drops the dark class for the Light theme', () => {
    applyTheme('light');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.classList.contains('dark')).toBe(false);
  });
});
