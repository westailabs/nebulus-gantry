import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Chat } from '../Chat';
import { useAuthStore } from '../../stores/authStore';
import { useChatStore } from '../../stores/chatStore';
import { useConfigStore } from '../../stores/configStore';
import { useDispatchStore } from '../../stores/dispatchStore';
import { chatApi, documentApi } from '../../services/api';
import { MAX_UPLOAD_BYTES, UPLOAD_TOO_LARGE_MESSAGE } from '../../utils/uploadLimit';

vi.mock('../../components/Sidebar', () => ({ Sidebar: () => <div data-testid="sidebar" /> }));
vi.mock('../../components/MessageList', () => ({ MessageList: () => <div data-testid="message-list" /> }));
vi.mock('../../components/PersonaSelector', () => ({ PersonaSelector: () => null }));
vi.mock('../../components/DocumentScopeSelector', () => ({ DocumentScopeSelector: () => null }));
vi.mock('../../components/ExportActions', () => ({ ExportActions: () => null }));
vi.mock('../../components/SituationMap', () => ({ SituationMap: () => null }));
vi.mock('../../services/api', () => ({
  chatApi: {
    createConversation: vi.fn(),
    getConversation: vi.fn(),
    deleteConversation: vi.fn(),
  },
  documentApi: {
    uploadDocument: vi.fn(),
    setDocumentScope: vi.fn(),
    deleteDocument: vi.fn(),
  },
  dispatchApi: { sendMessage: vi.fn() },
  modelsApi: { list: vi.fn().mockResolvedValue({ models: [] }) },
}));

const user = { id: 2, email: 'u@example.com', display_name: 'Sarah Chen', role: 'user' as const };

const created = {
  id: 15,
  title: 'New Thread',
  pinned: false,
  persona_id: null,
  persona_name: null,
  document_scope: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

function fileOfSize(name: string, size: number, type = 'text/plain'): File {
  const file = new File(['x'], name, { type });
  Object.defineProperty(file, 'size', { value: size });
  return file;
}

function emptyConversation(id = 15) {
  return {
    conversation: { ...created, id },
    messages: [],
  };
}

describe('Chat attachments', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({ user, isLoading: false, error: null });
    useConfigStore.setState({ demoMode: false, firmName: '', loaded: true });
    useDispatchStore.setState({ sidebarOpen: false, events: [] });
    useChatStore.setState({
      conversations: [],
      currentConversationId: null,
      isLoading: false,
      error: null,
    });
    vi.mocked(chatApi.createConversation).mockResolvedValue(created);
    vi.mocked(chatApi.getConversation).mockResolvedValue(emptyConversation());
    vi.mocked(chatApi.deleteConversation).mockResolvedValue({ message: 'deleted' });
    vi.mocked(documentApi.uploadDocument).mockResolvedValue({
      id: 9,
      filename: 'notes.txt',
      content_type: 'txt',
      file_size: 4,
      chunk_count: 1,
      status: 'ready',
      error_message: null,
      collection_id: null,
      created_at: '2026-01-01T00:00:00Z',
    });
    vi.mocked(documentApi.setDocumentScope).mockResolvedValue(created);
  });

  it('rejects an oversized file from the picker, paste, and drop before creating a conversation', async () => {
    render(<Chat />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [fileOfSize('too-big.pdf', MAX_UPLOAD_BYTES + 1)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent(UPLOAD_TOO_LARGE_MESSAGE);

    const textarea = screen.getByRole('textbox');
    fireEvent.paste(textarea, {
      clipboardData: {
        files: [fileOfSize('paste.png', MAX_UPLOAD_BYTES + 1, 'image/png')],
        items: [],
      },
    });
    fireEvent.drop(textarea.parentElement as HTMLElement, {
      dataTransfer: { files: [fileOfSize('drop.pdf', MAX_UPLOAD_BYTES + 1, 'application/pdf')] },
    });

    expect(chatApi.createConversation).not.toHaveBeenCalled();
    expect(documentApi.uploadDocument).not.toHaveBeenCalled();
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
  });

  it('allows a file of exactly 25 MiB', async () => {
    render(<Chat />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [fileOfSize('exact.txt', MAX_UPLOAD_BYTES)] },
    });
    await waitFor(() => expect(documentApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(chatApi.createConversation).toHaveBeenCalledTimes(1);
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
  });

  it('removes only the new empty conversation when a welcome-screen attach fails', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    render(<Chat />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [fileOfSize('notes.txt', 12)] } });

    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    await waitFor(() => expect(chatApi.deleteConversation).toHaveBeenCalledWith(15));
    expect(documentApi.deleteDocument).not.toHaveBeenCalled();
    expect(useChatStore.getState().currentConversationId).toBeNull();
    expect(screen.getByRole('alert')).toHaveTextContent('upload failed');
  });

  it('removes the empty thread but not the saved document when scope update fails', async () => {
    vi.mocked(documentApi.setDocumentScope).mockRejectedValue(new Error('scope failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('kept.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('scope failed');
    await waitFor(() => expect(chatApi.deleteConversation).toHaveBeenCalledWith(15));
    expect(documentApi.deleteDocument).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('scope failed');
  });

  it('does not delete a new conversation that already has messages', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    vi.mocked(chatApi.getConversation).mockResolvedValue({
      conversation: created,
      messages: [{
        id: 1,
        conversation_id: 15,
        role: 'user',
        content: 'already here',
        created_at: '2026-01-01T00:00:00Z',
      }],
    });
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    await waitFor(() => expect(chatApi.createConversation).toHaveBeenCalled());
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
  });

  it('does not delete an existing conversation or a saved document when attach fails', async () => {
    useChatStore.setState({ currentConversationId: 7, conversations: [{ ...created, id: 7 }] });
    vi.mocked(documentApi.uploadDocument).mockResolvedValue({
      id: 9,
      filename: 'kept.txt',
      content_type: 'txt',
      file_size: 4,
      chunk_count: 1,
      status: 'ready',
      error_message: null,
      collection_id: null,
      created_at: '2026-01-01T00:00:00Z',
    });
    vi.mocked(documentApi.setDocumentScope).mockRejectedValue(new Error('scope failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('kept.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('scope failed');
    await waitFor(() => expect(documentApi.uploadDocument).toHaveBeenCalled());
    expect(chatApi.createConversation).not.toHaveBeenCalled();
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
    expect(documentApi.deleteDocument).not.toHaveBeenCalled();
    expect(useChatStore.getState().currentConversationId).toBe(7);
  });

  it('keeps the upload error when empty-conversation cleanup fails', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    vi.mocked(chatApi.deleteConversation).mockRejectedValue(new Error('cleanup failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    expect(screen.queryByText('cleanup failed')).not.toBeInTheDocument();
    await waitFor(() => expect(chatApi.deleteConversation).toHaveBeenCalledWith(15));
  });

  it('does not delete a welcome-screen conversation when no user is signed in', async () => {
    useAuthStore.setState({ user: null, isLoading: false, error: null });
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    await waitFor(() => expect(chatApi.createConversation).toHaveBeenCalled());
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
  });
});
