import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Chat } from '../Chat';
import { useAuthStore } from '../../stores/authStore';
import { useChatStore } from '../../stores/chatStore';
import { useConfigStore } from '../../stores/configStore';
import { useDispatchStore } from '../../stores/dispatchStore';
import { chatApi } from '../../services/api';

vi.mock('../../components/Sidebar', () => ({ Sidebar: () => <div data-testid="sidebar" /> }));
vi.mock('../../components/MessageList', () => ({ MessageList: () => <div data-testid="message-list" /> }));
vi.mock('../../components/PersonaSelector', () => ({ PersonaSelector: () => null }));
vi.mock('../../components/DocumentScopeSelector', () => ({ DocumentScopeSelector: () => null }));
vi.mock('../../components/ExportActions', () => ({ ExportActions: () => null }));
vi.mock('../../components/SituationMap', () => ({ SituationMap: () => null }));
vi.mock('../../services/api', () => ({
  chatApi: {
    getConversation: vi.fn(),
    sendMessage: vi.fn(),
  },
  documentApi: {},
  dispatchApi: { sendMessage: vi.fn() },
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [] }) },
}));

const conversation = {
  id: 7,
  title: 'New Thread',
  pinned: false,
  persona_id: null,
  persona_name: null,
  document_scope: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

describe('Chat stream errors', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({
      user: { id: 2, email: 'u@example.com', display_name: 'Sarah Chen', role: 'user' },
      isLoading: false,
      error: null,
    });
    useConfigStore.setState({ demoMode: false, firmName: '', loaded: true });
    useDispatchStore.setState({ sidebarOpen: false, events: [] });
    useChatStore.setState({
      conversations: [conversation],
      currentConversationId: 7,
      isLoading: false,
      error: null,
      newChatNonce: 0,
    });
    vi.mocked(chatApi.getConversation).mockResolvedValue({
      conversation,
      messages: [],
    });
  });

  it('shows a stream error instead of a silent partial reply', async () => {
    vi.mocked(chatApi.sendMessage).mockImplementation(async function* () {
      yield { type: 'content', content: 'partial secret' };
      yield { type: 'error', detail: 'Conversation not found' };
    });

    render(<Chat />);
    const input = await screen.findByRole('textbox');
    fireEvent.change(input, { target: { value: 'Hello' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(await screen.findByText('Conversation not found')).toBeInTheDocument();
    expect(screen.queryByText('partial secret')).not.toBeInTheDocument();
  });
});
