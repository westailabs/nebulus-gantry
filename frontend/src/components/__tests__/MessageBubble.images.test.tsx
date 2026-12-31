import { render, screen } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import { MessageBubble } from '../MessageBubble';
import type { Message } from '../../types/api';

function message(role: 'assistant' | 'user', content: string): Message {
  return {
    id: 1,
    conversation_id: 1,
    role,
    content,
    created_at: new Date().toISOString(),
  };
}

describe('MessageBubble images', () => {
  it('renders an assistant image as alt text and does not create an image element', () => {
    const { container } = render(
      <MessageBubble
        message={message(
          'assistant',
          'See ![signed receipt](https://example.invalid/secret.png) below.',
        )}
      />,
    );
    expect(screen.getByText('signed receipt')).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
    expect(container.innerHTML).not.toContain('example.invalid');
  });

  it('uses [Image] when an assistant image has no alt text', () => {
    const { container } = render(
      <MessageBubble message={message('assistant', 'Blank ![](https://example.invalid/x.png)')} />,
    );
    expect(screen.getByText('[Image]')).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });

  it('keeps assistant links and leaves user image markdown unchanged', () => {
    const { container, rerender } = render(
      <MessageBubble
        message={message('assistant', 'Open [the notes](https://example.invalid/notes).')}
      />,
    );
    const link = screen.getByRole('link', { name: 'the notes' });
    expect(link).toHaveAttribute('href', 'https://example.invalid/notes');
    expect(container.querySelector('img')).toBeNull();

    rerender(
      <MessageBubble
        message={message('user', 'Look: ![signed receipt](https://example.invalid/secret.png)')}
      />,
    );
    expect(
      screen.getByText('Look: ![signed receipt](https://example.invalid/secret.png)'),
    ).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });
});
