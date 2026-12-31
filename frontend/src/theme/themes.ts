export const THEME_STORAGE_KEY = 'nebulus-theme';

export const THEME_IDS = [
  'gantry-dark',
  'light',
  'cyberpunk',
  'dracula',
  'nord',
  'monokai',
  'solarized-dark',
  'railscasts',
  'grok-bot',
] as const;

export type ThemeId = (typeof THEME_IDS)[number];

export interface ThemeTokens {
  bg: string;
  surface: string;
  surface2: string;
  border: string;
  text: string;
  textSecondary: string;
  muted: string;
  hover: string;
  accent: string;
  accentHover: string;
  accentFg: string;
  success: string;
  warning: string;
  danger: string;
  codeBg: string;
  codeText: string;
  scrollbar: string;
  scrollbarHover: string;
  focus: string;
  userBubble: string;
  userBubbleFg: string;
}

export interface ThemePreset {
  id: ThemeId;
  label: string;
  scheme: 'dark' | 'light';
  preview: {
    bg: string;
    surface: string;
    accent: string;
    text: string;
  };
  tokens: ThemeTokens;
}

const GANTRY_DARK_TOKENS: ThemeTokens = {
  bg: '#111827',
  surface: '#1F2937',
  surface2: '#374151',
  border: '#374151',
  text: '#F3F4F6',
  textSecondary: '#D1D5DB',
  muted: '#9CA3AF',
  hover: '#4B5563',
  accent: '#2563EB',
  accentHover: '#3B82F6',
  accentFg: '#FFFFFF',
  success: '#4ADE80',
  warning: '#FACC15',
  danger: '#F87171',
  codeBg: '#111827',
  codeText: '#F3F4F6',
  scrollbar: '#5C5C64',
  scrollbarHover: '#7A7A84',
  focus: '#3B82F6',
  userBubble: '#0E7490',
  userBubbleFg: '#FFFFFF',
};

export const THEMES: ThemePreset[] = [
  {
    id: 'gantry-dark',
    label: 'Gantry Dark',
    scheme: 'dark',
    preview: { bg: '#111827', surface: '#1F2937', accent: '#2563EB', text: '#F3F4F6' },
    tokens: GANTRY_DARK_TOKENS,
  },
  {
    id: 'light',
    label: 'Light',
    scheme: 'light',
    preview: { bg: '#F6F6F6', surface: '#FFFFFF', accent: '#2563EB', text: '#111827' },
    tokens: {
      bg: '#F6F6F6',
      surface: '#FFFFFF',
      surface2: '#E5E7EB',
      border: '#D1D5DB',
      text: '#111827',
      textSecondary: '#1F2937',
      muted: '#4B5563',
      hover: '#E5E7EB',
      accent: '#2563EB',
      accentHover: '#1D4ED8',
      accentFg: '#FFFFFF',
      success: '#047857',
      warning: '#B45309',
      danger: '#B91C1C',
      codeBg: '#E5E7EB',
      codeText: '#111827',
      scrollbar: '#9CA3AF',
      scrollbarHover: '#6B7280',
      focus: '#2563EB',
      userBubble: '#0E7490',
      userBubbleFg: '#FFFFFF',
    },
  },
  {
    id: 'cyberpunk',
    label: 'Cyberpunk',
    scheme: 'dark',
    preview: { bg: '#07070C', surface: '#101018', accent: '#FF2BD6', text: '#F4F7FF' },
    tokens: {
      bg: '#07070C',
      surface: '#101018',
      surface2: '#181824',
      border: '#1A6A78',
      text: '#F4F7FF',
      textSecondary: '#D5DCF0',
      muted: '#A8B0CC',
      hover: '#222233',
      accent: '#FF2BD6',
      accentHover: '#FF5CE1',
      accentFg: '#0A0A0F',
      success: '#3DFF9A',
      warning: '#FFE566',
      danger: '#FF6B8A',
      codeBg: '#05050A',
      codeText: '#E8FBFF',
      scrollbar: '#3A3A55',
      scrollbarHover: '#00F0FF',
      focus: '#00F0FF',
      userBubble: '#0B3A44',
      userBubbleFg: '#E8FBFF',
    },
  },
  {
    id: 'dracula',
    label: 'Dracula',
    scheme: 'dark',
    preview: { bg: '#282A36', surface: '#343746', accent: '#BD93F9', text: '#F8F8F2' },
    tokens: {
      bg: '#282A36',
      surface: '#343746',
      surface2: '#44475A',
      border: '#6272A4',
      text: '#F8F8F2',
      textSecondary: '#E6E6E6',
      muted: '#B4BCD9',
      hover: '#44475A',
      accent: '#BD93F9',
      accentHover: '#D6BCFA',
      accentFg: '#282A36',
      success: '#50FA7B',
      warning: '#F1FA8C',
      danger: '#FF5555',
      codeBg: '#21222C',
      codeText: '#F8F8F2',
      scrollbar: '#6272A4',
      scrollbarHover: '#BD93F9',
      focus: '#8BE9FD',
      userBubble: '#44475A',
      userBubbleFg: '#F8F8F2',
    },
  },
  {
    id: 'nord',
    label: 'Nord',
    scheme: 'dark',
    preview: { bg: '#2E3440', surface: '#3B4252', accent: '#88C0D0', text: '#ECEFF4' },
    tokens: {
      bg: '#2E3440',
      surface: '#3B4252',
      surface2: '#434C5E',
      border: '#4C566A',
      text: '#ECEFF4',
      textSecondary: '#E5E9F0',
      muted: '#D8DEE9',
      hover: '#4C566A',
      accent: '#88C0D0',
      accentHover: '#8FBCBB',
      accentFg: '#2E3440',
      success: '#A3BE8C',
      warning: '#EBCB8B',
      danger: '#E89AA0',
      codeBg: '#3B4252',
      codeText: '#ECEFF4',
      scrollbar: '#4C566A',
      scrollbarHover: '#88C0D0',
      focus: '#88C0D0',
      userBubble: '#434C5E',
      userBubbleFg: '#ECEFF4',
    },
  },
  {
    id: 'monokai',
    label: 'Monokai',
    scheme: 'dark',
    preview: { bg: '#272822', surface: '#2D2E27', accent: '#C2185B', text: '#F8F8F2' },
    tokens: {
      bg: '#272822',
      surface: '#2D2E27',
      surface2: '#3E3D32',
      border: '#49483E',
      text: '#F8F8F2',
      textSecondary: '#E6E6D8',
      muted: '#C0BCA6',
      hover: '#3E3D32',
      accent: '#C2185B',
      accentHover: '#D4145A',
      accentFg: '#FFFFFF',
      success: '#A6E22E',
      warning: '#E6DB74',
      danger: '#FF5C8A',
      codeBg: '#1E1F1C',
      codeText: '#F8F8F2',
      scrollbar: '#75715E',
      scrollbarHover: '#A6E22E',
      focus: '#66D9EF',
      userBubble: '#3E3D32',
      userBubbleFg: '#F8F8F2',
    },
  },
  {
    id: 'solarized-dark',
    label: 'Solarized Dark',
    scheme: 'dark',
    preview: { bg: '#002B36', surface: '#073642', accent: '#1A6FA8', text: '#EEE8D5' },
    tokens: {
      bg: '#002B36',
      surface: '#073642',
      surface2: '#0A3F4C',
      border: '#586E75',
      text: '#EEE8D5',
      textSecondary: '#93A1A1',
      muted: '#93A1A1',
      hover: '#0A3F4C',
      accent: '#1A6FA8',
      accentHover: '#268BD2',
      accentFg: '#FFFFFF',
      success: '#859900',
      warning: '#B58900',
      danger: '#F07167',
      codeBg: '#00212B',
      codeText: '#EEE8D5',
      scrollbar: '#586E75',
      scrollbarHover: '#93A1A1',
      focus: '#2AA198',
      userBubble: '#0A3F4C',
      userBubbleFg: '#EEE8D5',
    },
  },
  {
    id: 'railscasts',
    label: 'Railscasts',
    scheme: 'dark',
    preview: { bg: '#2B2B2B', surface: '#323232', accent: '#CC7833', text: '#E6E1DC' },
    tokens: {
      bg: '#2B2B2B',
      surface: '#323232',
      surface2: '#3A3A3A',
      border: '#5A647E',
      text: '#E6E1DC',
      textSecondary: '#D4CFC8',
      muted: '#CDB07A',
      hover: '#404656',
      accent: '#CC7833',
      accentHover: '#D4894A',
      accentFg: '#1A1A1A',
      success: '#A5C261',
      warning: '#FFC66D',
      danger: '#FF9A8C',
      codeBg: '#232323',
      codeText: '#E6E1DC',
      scrollbar: '#5A647E',
      scrollbarHover: '#6D9CBE',
      focus: '#7AABCB',
      userBubble: '#3A3A3A',
      userBubbleFg: '#E6E1DC',
    },
  },
  {
    id: 'grok-bot',
    label: 'Grok Bot',
    scheme: 'dark',
    preview: { bg: '#121212', surface: '#212121', accent: '#2F80ED', text: '#EDEDED' },
    tokens: {
      bg: '#121212',
      surface: '#212121',
      surface2: '#212121',
      border: '#2A2A2A',
      text: '#EDEDED',
      textSecondary: '#C8C8C8',
      muted: '#9A9A9A',
      hover: '#2A2A2A',
      accent: '#2F80ED',
      accentHover: '#4C97F0',
      accentFg: '#121212',
      success: '#1FBF72',
      warning: '#E0B040',
      danger: '#F08080',
      codeBg: '#0E0E0E',
      codeText: '#EDEDED',
      scrollbar: '#2A2A2A',
      scrollbarHover: '#9A9A9A',
      focus: '#4C97F0',
      userBubble: '#2A2A2A',
      userBubbleFg: '#EDEDED',
    },
  },
];

const THEME_BY_ID = new Map(THEMES.map((theme) => [theme.id, theme]));

export function isThemeId(value: string | null | undefined): value is ThemeId {
  return THEME_IDS.includes(value as ThemeId);
}

export function resolveThemeId(value: string | null | undefined): ThemeId {
  if (value === 'dark') return 'gantry-dark';
  if (isThemeId(value)) return value;
  return 'gantry-dark';
}

export function getTheme(id: ThemeId): ThemePreset {
  return THEME_BY_ID.get(id) ?? THEMES[0];
}

export function getStoredThemeId(): ThemeId {
  try {
    return resolveThemeId(localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return 'gantry-dark';
  }
}

function grayRamp(theme: ThemePreset): Record<string, string> {
  if (theme.id === 'gantry-dark') {
    return {
      50: '#F9FAFB',
      100: '#F3F4F6',
      200: '#E5E7EB',
      300: '#D1D5DB',
      400: '#9CA3AF',
      500: '#6B7280',
      600: '#4B5563',
      700: '#374151',
      800: '#1F2937',
      900: '#111827',
      950: '#030712',
    };
  }
  const { tokens, scheme } = theme;
  if (scheme === 'light') {
    return {
      50: tokens.text,
      100: tokens.text,
      200: tokens.textSecondary,
      300: tokens.textSecondary,
      400: tokens.muted,
      500: tokens.muted,
      600: tokens.border,
      700: tokens.surface2,
      800: tokens.surface,
      900: tokens.bg,
      950: tokens.bg,
    };
  }
  return {
    50: tokens.text,
    100: tokens.text,
    200: tokens.text,
    300: tokens.textSecondary,
    400: tokens.muted,
    500: tokens.muted,
    600: tokens.hover,
    700: tokens.surface2,
    800: tokens.surface,
    900: tokens.bg,
    950: tokens.codeBg,
  };
}

function applyTokens(theme: ThemePreset): void {
  const root = document.documentElement;
  const { tokens } = theme;
  const gray = grayRamp(theme);
  const vars: Record<string, string> = {
    '--n-bg': theme.id === 'gantry-dark' ? '#141416' : tokens.bg,
    '--n-panel': theme.id === 'gantry-dark' ? '#222226' : tokens.surface,
    '--n-panel-2': theme.id === 'gantry-dark' ? '#2A2A30' : tokens.surface2,
    '--n-text': theme.id === 'gantry-dark' ? '#F2F2F2' : tokens.text,
    '--n-text-secondary': theme.id === 'gantry-dark' ? '#C8C8C8' : tokens.textSecondary,
    '--n-muted': theme.id === 'gantry-dark' ? '#969696' : tokens.muted,
    '--n-border': theme.id === 'gantry-dark' ? '#3C3C42' : tokens.border,
    '--n-hover': theme.id === 'gantry-dark' ? '#333333' : tokens.hover,
    '--n-accent': theme.id === 'gantry-dark' ? '#6F75EC' : tokens.accent,
    '--n-accent-hover': theme.id === 'gantry-dark' ? '#8B90F0' : tokens.accentHover,
    '--n-accent-fg': tokens.accentFg,
    '--n-accent-weak': theme.id === 'gantry-dark' ? 'rgb(111 117 236 / 14%)' : `${tokens.accent}24`,
    '--n-accent-ghost': theme.id === 'gantry-dark' ? 'rgb(111 117 236 / 8%)' : `${tokens.accent}14`,
    '--n-success': tokens.success,
    '--n-warning': tokens.warning,
    '--n-danger': tokens.danger,
    '--n-code-bg': tokens.codeBg,
    '--n-code-text': tokens.codeText,
    '--n-scrollbar': tokens.scrollbar,
    '--n-scrollbar-hover': tokens.scrollbarHover,
    '--n-focus': tokens.focus,
    '--n-user-bubble': tokens.userBubble,
    '--n-user-bubble-fg': tokens.userBubbleFg,
    '--n-blue-200': theme.id === 'gantry-dark' ? '#BFDBFE' : tokens.text,
    '--n-blue-300': theme.id === 'gantry-dark' ? '#93C5FD' : tokens.accentHover,
    '--n-blue-400': theme.id === 'gantry-dark' ? '#60A5FA' : tokens.accentHover,
    '--n-blue-500': theme.id === 'gantry-dark' ? '#3B82F6' : tokens.accentHover,
    '--n-blue-600': theme.id === 'gantry-dark' ? '#2563EB' : tokens.accent,
    '--n-blue-700': theme.id === 'gantry-dark' ? '#1D4ED8' : tokens.accentHover,
    '--n-cyan-200': theme.id === 'gantry-dark' ? '#A5F3FC' : tokens.accentHover,
    '--n-cyan-300': theme.id === 'gantry-dark' ? '#67E8F9' : tokens.accentHover,
    '--n-cyan-400': theme.id === 'gantry-dark' ? '#22D3EE' : tokens.focus,
    '--n-cyan-700': theme.id === 'gantry-dark' ? '#0E7490' : tokens.userBubble,
    '--n-green-400': theme.id === 'gantry-dark' ? '#4ADE80' : tokens.success,
    '--n-red-400': theme.id === 'gantry-dark' ? '#F87171' : tokens.danger,
    '--n-yellow-400': theme.id === 'gantry-dark' ? '#FACC15' : tokens.warning,
    '--n-yellow-500': theme.id === 'gantry-dark' ? '#EAB308' : tokens.warning,
    '--n-amber-400': theme.id === 'gantry-dark' ? '#FBBF24' : tokens.warning,
  };
  for (const [step, value] of Object.entries(gray)) {
    vars[`--n-gray-${step}`] = value;
  }
  for (const [name, value] of Object.entries(vars)) {
    root.style.setProperty(name, value);
  }
}

export function applyTheme(id: string, persist = true): ThemeId {
  const themeId = resolveThemeId(id);
  const theme = getTheme(themeId);
  const root = document.documentElement;
  root.dataset.theme = themeId;
  root.classList.toggle('dark', theme.scheme === 'dark');
  applyTokens(theme);
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, themeId);
    } catch {
      // Ignore quota / private-mode failures; the in-memory theme still applies.
    }
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event('gantry-theme'));
  }
  return themeId;
}

export function bootTheme(): ThemeId {
  return applyTheme(getStoredThemeId(), false);
}
