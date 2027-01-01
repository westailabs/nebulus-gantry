import { StrictMode } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Chat } from '../Chat';
import { useAuthStore } from '../../stores/authStore';
import { useChatStore } from '../../stores/chatStore';
import { useConfigStore } from '../../stores/configStore';
import { useDispatchStore } from '../../stores/dispatchStore';
import { chatApi, documentApi } from '../../services/api';
import { MAX_UPLOAD_BYTES, uploadTooLargeMessage, UPLOAD_TOO_LARGE_MESSAGE } from '../../utils/uploadLimit';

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
    deleteConversationIfEmpty: vi.fn(),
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
      newChatNonce: 0,
    });
    vi.mocked(chatApi.createConversation).mockResolvedValue(created);
    vi.mocked(chatApi.getConversation).mockResolvedValue(emptyConversation());
    vi.mocked(chatApi.deleteConversation).mockResolvedValue({ message: 'deleted' });
    vi.mocked(chatApi.deleteConversationIfEmpty).mockResolvedValue({ deleted: true });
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
    expect(chatApi.deleteConversationIfEmpty).not.toHaveBeenCalled();
  });

  it('names every oversized file in a drop and still uploads the files that fit', async () => {
    render(<Chat />);
    const textarea = screen.getByRole('textbox');
    fireEvent.drop(textarea.parentElement as HTMLElement, {
      dataTransfer: {
        files: [
          fileOfSize('too-big.pdf', MAX_UPLOAD_BYTES + 1),
          fileOfSize('notes.txt', 12),
          fileOfSize('also-big.png', MAX_UPLOAD_BYTES + 8, 'image/png'),
        ],
      },
    });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(uploadTooLargeMessage('too-big.pdf'));
    expect(alert).toHaveTextContent(uploadTooLargeMessage('also-big.png'));
    await waitFor(() => expect(documentApi.uploadDocument).toHaveBeenCalledTimes(1));
    expect(chatApi.createConversation).toHaveBeenCalledTimes(1);
    expect(chatApi.deleteConversationIfEmpty).not.toHaveBeenCalled();
  });

  it('continues the batch after a server failure and names the failed file', async () => {
    vi.mocked(documentApi.uploadDocument)
      .mockRejectedValueOnce(new Error('upload failed'))
      .mockResolvedValueOnce({
        id: 10,
        filename: 'second.txt',
        content_type: 'txt',
        file_size: 4,
        chunk_count: 1,
        status: 'ready',
        error_message: null,
        collection_id: null,
        created_at: '2026-01-01T00:00:00Z',
      });
    render(<Chat />);
    const textarea = screen.getByRole('textbox');
    fireEvent.drop(textarea.parentElement as HTMLElement, {
      dataTransfer: {
        files: [fileOfSize('notes.txt', 12), fileOfSize('second.txt', 12)],
      },
    });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('notes.txt: upload failed');
    await waitFor(() => expect(documentApi.uploadDocument).toHaveBeenCalledTimes(2));
    expect(chatApi.deleteConversationIfEmpty).not.toHaveBeenCalled();
  });

  it('names every file that was not uploaded when the thread cannot be created', async () => {
    vi.mocked(chatApi.createConversation).mockRejectedValue(new Error('could not start'));
    render(<Chat />);
    const textarea = screen.getByRole('textbox');
    fireEvent.drop(textarea.parentElement as HTMLElement, {
      dataTransfer: {
        files: [fileOfSize('notes.txt', 12), fileOfSize('second.txt', 12)],
      },
    });
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('could not start');
    expect(alert).toHaveTextContent('Not uploaded: notes.txt, second.txt');
    expect(documentApi.uploadDocument).not.toHaveBeenCalled();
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
    await waitFor(() => expect(chatApi.deleteConversationIfEmpty).toHaveBeenCalledWith(15, {
      title: 'New Thread',
      pinned: false,
      persona_id: null,
      document_scope: null,
      updated_at: '2026-01-01T00:00:00Z',
    }));
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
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
    await waitFor(() => expect(chatApi.deleteConversationIfEmpty).toHaveBeenCalledWith(15, {
      title: 'New Thread',
      pinned: false,
      persona_id: null,
      document_scope: null,
      updated_at: '2026-01-01T00:00:00Z',
    }));
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
    expect(documentApi.deleteDocument).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent('scope failed');
  });

  it('keeps the conversation when the server refuses the empty delete', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    vi.mocked(chatApi.deleteConversationIfEmpty).mockResolvedValue({ deleted: false });
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    await waitFor(() => expect(chatApi.deleteConversationIfEmpty).toHaveBeenCalled());
    expect(chatApi.deleteConversation).not.toHaveBeenCalled();
    expect(useChatStore.getState().currentConversationId).toBe(15);
  });

  it('sends the creation snapshot even if the thread changes before cleanup', async () => {
    vi.mocked(documentApi.uploadDocument).mockImplementation(async () => {
      useChatStore.setState((state) => ({
        conversations: state.conversations.map((conversation) => (
          conversation.id === 15 ? { ...conversation, title: 'Renamed', pinned: true } : conversation
        )),
      }));
      throw new Error('upload failed');
    });
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    await waitFor(() => expect(chatApi.deleteConversationIfEmpty).toHaveBeenCalledWith(15, {
      title: 'New Thread',
      pinned: false,
      persona_id: null,
      document_scope: null,
      updated_at: '2026-01-01T00:00:00Z',
    }));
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
    expect(chatApi.deleteConversationIfEmpty).not.toHaveBeenCalled();
    expect(documentApi.deleteDocument).not.toHaveBeenCalled();
    expect(useChatStore.getState().currentConversationId).toBe(7);
  });

  it('keeps the upload error when empty-conversation cleanup fails', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    vi.mocked(chatApi.deleteConversationIfEmpty).mockRejectedValue(new Error('cleanup failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    expect(screen.queryByText('cleanup failed')).not.toBeInTheDocument();
    await waitFor(() => expect(chatApi.deleteConversationIfEmpty).toHaveBeenCalledWith(15, {
      title: 'New Thread',
      pinned: false,
      persona_id: null,
      document_scope: null,
      updated_at: '2026-01-01T00:00:00Z',
    }));
  });

  it('keeps a failed-attempt error under StrictMode until the welcome screen is left', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    render(
      <StrictMode>
        <Chat />
      </StrictMode>,
    );
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    useChatStore.getState().selectConversation(7);
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    useChatStore.getState().selectConversation(null);
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });

  it('clears a welcome-screen attach error after leaving and returning', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    const { unmount } = render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    useChatStore.getState().selectConversation(7);
    expect(await screen.findByTestId('message-list')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    useChatStore.getState().selectConversation(null);
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    unmount();
    render(<Chat />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('clears a welcome-screen attach error after navigating away and back', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));

    function Harness() {
      const navigate = useNavigate();
      return (
        <>
          <button type="button" onClick={() => navigate('/away')}>Leave chat</button>
          <button type="button" onClick={() => navigate('/')}>Back to chat</button>
          <Routes>
            <Route path="/" element={<Chat />} />
            <Route path="/away" element={<div>away</div>} />
          </Routes>
        </>
      );
    }

    render(
      <MemoryRouter initialEntries={['/']}>
        <Harness />
      </MemoryRouter>,
    );
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    fireEvent.click(screen.getByRole('button', { name: 'Leave chat' }));
    expect(await screen.findByText('away')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Back to chat' }));
    expect(await screen.findByRole('textbox')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('clears a welcome-screen attach error when a new chat starts', async () => {
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    useChatStore.getState().beginNewChat();
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });

  it('clears a stale attach error when returning to the welcome screen', async () => {
    useChatStore.setState({ currentConversationId: 7, conversations: [{ ...created, id: 7 }] });
    vi.mocked(documentApi.uploadDocument).mockRejectedValue(new Error('upload failed'));
    render(<Chat />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [fileOfSize('notes.txt', 12)] },
    });
    expect(await screen.findByRole('alert')).toHaveTextContent('upload failed');
    useChatStore.getState().selectConversation(null);
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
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
    expect(chatApi.deleteConversationIfEmpty).not.toHaveBeenCalled();
  });
});
