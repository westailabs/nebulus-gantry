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
  it('exposes the named presets with Gantry Dark first', () => {
    expect(THEMES.map((theme) => theme.id)).toEqual([
      'gantry-dark',
      'light',
      'cyberpunk',
      'dracula',
      'nord',
      'monokai',
      'solarized-dark',
      'railscasts',
      'grok-bot',
    ]);
    expect(THEMES.map((theme) => theme.label)).toEqual([
      'Gantry Dark',
      'Light',
      'Cyberpunk',
      'Dracula',
      'Nord',
      'Monokai',
      'Solarized Dark',
      'Railscasts',
      'Grok Bot',
    ]);
  });

  it('maps Railscasts and Grok Bot onto the shared token set', () => {
    const railscasts = THEMES.find((theme) => theme.id === 'railscasts');
    const grokBot = THEMES.find((theme) => theme.id === 'grok-bot');
    expect(railscasts?.tokens).toMatchObject({
      bg: '#2B2B2B',
      surface: '#323232',
      surface2: '#3A3A3A',
      border: '#5A647E',
      text: '#E6E1DC',
      accent: '#CC7833',
      success: '#A5C261',
      warning: '#FFC66D',
      muted: '#CDB07A',
      hover: '#404656',
      danger: '#FF9A8C',
      userBubble: '#3A3A3A',
    });
    expect(grokBot?.tokens).toMatchObject({
      bg: '#121212',
      surface: '#212121',
      border: '#2A2A2A',
      text: '#EDEDED',
      muted: '#9A9A9A',
      accent: '#2F80ED',
      success: '#1FBF72',
      userBubble: '#2A2A2A',
      userBubbleFg: '#EDEDED',
    });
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

  it('keeps Railscasts error text readable and Grok Bot success text at WCAG AA', () => {
    const railscasts = THEMES.find((theme) => theme.id === 'railscasts');
    const grokBot = THEMES.find((theme) => theme.id === 'grok-bot');
    expect(contrastRatio(railscasts!.tokens.danger, railscasts!.tokens.bg)).toBeGreaterThanOrEqual(5.5);
    expect(contrastRatio(railscasts!.tokens.danger, railscasts!.tokens.surface)).toBeGreaterThanOrEqual(5.5);
    expect(contrastRatio(railscasts!.tokens.danger, railscasts!.tokens.surface2)).toBeGreaterThanOrEqual(5.5);
    expect(contrastRatio(railscasts!.tokens.textSecondary, railscasts!.tokens.hover)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(railscasts!.tokens.muted, railscasts!.tokens.hover)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(grokBot!.tokens.success, grokBot!.tokens.bg)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(grokBot!.tokens.success, grokBot!.tokens.surface)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(grokBot!.tokens.success, '#1A3A27')).toBeGreaterThanOrEqual(4.5);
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

  it('applies and persists Railscasts and Grok Bot', () => {
    applyTheme('railscasts');
    expect(document.documentElement.dataset.theme).toBe('railscasts');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('railscasts');
    expect(document.documentElement.style.getPropertyValue('--n-bg')).toBe('#2B2B2B');
    expect(document.documentElement.style.getPropertyValue('--n-accent')).toBe('#CC7833');

    applyTheme('grok-bot');
    expect(document.documentElement.dataset.theme).toBe('grok-bot');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('grok-bot');
    expect(document.documentElement.style.getPropertyValue('--n-bg')).toBe('#121212');
    expect(document.documentElement.style.getPropertyValue('--n-user-bubble')).toBe('#2A2A2A');
  });
});
