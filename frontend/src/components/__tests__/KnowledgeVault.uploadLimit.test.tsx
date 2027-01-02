import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { KnowledgeVault } from '../KnowledgeVault';
import { useConfigStore } from '../../stores/configStore';
import { useDocumentStore } from '../../stores/documentStore';
import { showError } from '../../stores/toastStore';
import { MAX_UPLOAD_BYTES, UPLOAD_TOO_LARGE_MESSAGE } from '../../utils/uploadLimit';

vi.mock('../../stores/toastStore', () => ({
  showError: vi.fn(),
}));

function fileOfSize(name: string, size: number): File {
  const file = new File(['x'], name, { type: 'text/plain' });
  Object.defineProperty(file, 'size', { value: size });
  return file;
}

describe('Knowledge Vault upload size', () => {
  const uploadDocument = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    useConfigStore.setState({ demoMode: false, firmName: '', loaded: true });
    useDocumentStore.setState({
      collections: [],
      documents: [],
      selectedCollectionId: null,
      isLoading: false,
      error: null,
      uploadDocument,
      fetchCollections: vi.fn(),
      fetchDocuments: vi.fn(),
    } as never);
  });

  it('rejects a file larger than 25 MiB before upload and allows exactly 25 MiB', async () => {
    render(<KnowledgeVault />);
    fireEvent.click(screen.getByRole('button', { name: /Knowledge Vault/ }));
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;

    fireEvent.change(input, {
      target: { files: [fileOfSize('too-big.pdf', MAX_UPLOAD_BYTES + 1)] },
    });
    expect(uploadDocument).not.toHaveBeenCalled();
    expect(showError).toHaveBeenCalledWith(UPLOAD_TOO_LARGE_MESSAGE);

    await act(async () => {
      fireEvent.change(input, {
        target: { files: [fileOfSize('exact.pdf', MAX_UPLOAD_BYTES)] },
      });
    });
    expect(uploadDocument).toHaveBeenCalledTimes(1);
    expect(uploadDocument.mock.calls[0][0].name).toBe('exact.pdf');
  });
});
