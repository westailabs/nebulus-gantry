import { describe, expect, it } from 'vitest';
import {
  MAX_PROMPT_FILE_BYTES,
  SYSTEM_PROMPT_MAX_LENGTH,
  parsePersonaPromptFile,
  validatePersonaPromptFile,
} from '../personaPromptFile';

function makeFile(name: string, contents: string, type = 'text/plain'): File {
  return new File([contents], name, { type });
}

describe('validatePersonaPromptFile', () => {
  it('accepts .md and .txt files', () => {
    expect(validatePersonaPromptFile(makeFile('AGENT.md', 'hello'))).toBeNull();
    expect(validatePersonaPromptFile(makeFile('prompt.txt', 'hello'))).toBeNull();
  });

  it('rejects other extensions with a clear error', () => {
    const error = validatePersonaPromptFile(makeFile('notes.pdf', 'hello'));
    expect(error).toMatch(/\.md|\.txt/i);
  });

  it('rejects oversized files with a clear error', () => {
    const big = new File([new Uint8Array(MAX_PROMPT_FILE_BYTES + 1)], 'AGENT.md', {
      type: 'text/markdown',
    });
    const error = validatePersonaPromptFile(big);
    expect(error).toMatch(/too large|size/i);
  });
});

describe('parsePersonaPromptFile', () => {
  it('uses the whole file as the prompt when there is no frontmatter', () => {
    const parsed = parsePersonaPromptFile('You are a helpful assistant.');
    expect(parsed.system_prompt).toBe('You are a helpful assistant.');
    expect(parsed.name).toBeUndefined();
  });

  it('prefills name, description, and temperature from YAML frontmatter', () => {
    const parsed = parsePersonaPromptFile(`---
name: Technical Writer
description: Writes product docs
temperature: 0.4
---
You write clear documentation.
`);
    expect(parsed.name).toBe('Technical Writer');
    expect(parsed.description).toBe('Writes product docs');
    expect(parsed.temperature).toBe(0.4);
    expect(parsed.system_prompt).toBe('You write clear documentation.');
  });

  it('does not execute frontmatter values', () => {
    const parsed = parsePersonaPromptFile(`---
name: Safe
description: !!js/function 'function (){ return 1 }'
temperature: 0.7
---
Body
`);
    expect(parsed.name).toBe('Safe');
    expect(parsed.description).toContain('!!js/function');
    expect(parsed.system_prompt).toBe('Body');
  });

  it('rejects prompt bodies longer than the server limit', () => {
    expect(() =>
      parsePersonaPromptFile('x'.repeat(SYSTEM_PROMPT_MAX_LENGTH + 1)),
    ).toThrow(/too large|limit|characters/i);
  });
});
