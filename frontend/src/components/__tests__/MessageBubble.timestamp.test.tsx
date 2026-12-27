import { describe, it, expect, beforeAll } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MessageBubble } from '../MessageBubble';
import type { Message } from '../../types/api';

beforeAll(() => {
  process.env.TZ = 'America/Chicago';
});

const naiveUtcMessage: Message = {
  id: 1,
  conversation_id: 1,
  role: 'user',
  content: 'Good evening',
  created_at: '2026-12-28T04:48:00',
};

describe('MessageBubble timestamps', () => {
  it('renders naive UTC API timestamps in the viewer local timezone', () => {
    render(<MessageBubble message={naiveUtcMessage} />);
    // 04:48 UTC is 10:48 PM US Central, not 04:48 AM.
    expect(screen.getByText('10:48 PM')).toBeInTheDocument();
    expect(screen.queryByText('04:48 AM')).not.toBeInTheDocument();
  });

  it('renders explicit UTC timestamps in the viewer local timezone', () => {
    render(
      <MessageBubble
        message={{ ...naiveUtcMessage, created_at: '2026-12-28T04:48:00Z' }}
      />,
    );
    expect(screen.getByText('10:48 PM')).toBeInTheDocument();
  });
});
