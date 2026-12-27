/** Keep in sync with backend.schemas.persona.SYSTEM_PROMPT_MAX_LENGTH. */
export const SYSTEM_PROMPT_MAX_LENGTH = 32768;
/** 64 KiB is enough for a 32 KiB prompt plus UTF-8 overhead and frontmatter. */
export const MAX_PROMPT_FILE_BYTES = 64 * 1024;

const ALLOWED_EXTENSION = /\.(md|txt)$/i;

export interface ParsedPersonaPromptFile {
  system_prompt: string;
  name?: string;
  description?: string;
  temperature?: number;
}

export function validatePersonaPromptFile(file: File): string | null {
  if (!ALLOWED_EXTENSION.test(file.name)) {
    return 'Only .md and .txt files can be uploaded.';
  }
  if (file.size > MAX_PROMPT_FILE_BYTES) {
    return `File is too large. Maximum size is ${MAX_PROMPT_FILE_BYTES / 1024} KB.`;
  }
  return null;
}

function unquote(value: string): string {
  if (
    (value.startsWith('"') && value.endsWith('"') && value.length >= 2) ||
    (value.startsWith("'") && value.endsWith("'") && value.length >= 2)
  ) {
    return value.slice(1, -1);
  }
  return value;
}

function parseFrontmatter(block: string): Omit<ParsedPersonaPromptFile, 'system_prompt'> {
  const fields: Omit<ParsedPersonaPromptFile, 'system_prompt'> = {};
  for (const line of block.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith('#')) continue;
    const colon = trimmed.indexOf(':');
    if (colon <= 0) continue;
    const key = trimmed.slice(0, colon).trim();
    const raw = unquote(trimmed.slice(colon + 1).trim());
    if (!raw) continue;
    if (key === 'name') fields.name = raw.slice(0, 100);
    if (key === 'description') fields.description = raw.slice(0, 500);
    if (key === 'temperature') {
      const temperature = Number(raw);
      if (Number.isFinite(temperature) && temperature >= 0 && temperature <= 2) {
        fields.temperature = temperature;
      }
    }
  }
  return fields;
}

export function readFileAsText(file: File): Promise<string> {
  if (typeof file.text === 'function') {
    return file.text();
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ''));
    reader.onerror = () =>
      reject(reader.error ?? new Error('Could not read the file.'));
    reader.readAsText(file);
  });
}

export function parsePersonaPromptFile(text: string): ParsedPersonaPromptFile {
  const normalized = text.replace(/^\uFEFF/, '');
  let body = normalized;
  let fields: Omit<ParsedPersonaPromptFile, 'system_prompt'> = {};

  const frontmatter = normalized.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/);
  if (frontmatter) {
    fields = parseFrontmatter(frontmatter[1]);
    body = frontmatter[2];
  }

  const system_prompt = body.replace(/^\uFEFF/, '').replace(/^\r?\n/, '').replace(/\s+$/, '');
  if (!system_prompt.trim()) {
    throw new Error('The file does not contain a system prompt.');
  }
  if (system_prompt.length > SYSTEM_PROMPT_MAX_LENGTH) {
    throw new Error(
      `System prompt is too large. Maximum length is ${SYSTEM_PROMPT_MAX_LENGTH} characters.`,
    );
  }
  return { ...fields, system_prompt };
}
