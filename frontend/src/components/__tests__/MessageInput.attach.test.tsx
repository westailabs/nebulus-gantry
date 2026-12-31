import { useState } from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';
import { MessageInput } from '../MessageInput';

function PendingAttach() {
  const [attaching, setAttaching] = useState(false);
  return (
    <MessageInput
      onSend={vi.fn()}
      attaching={attaching}
      onAttach={() => {
        setAttaching(true);
        return new Promise(() => undefined);
      }}
    />
  );
}

vi.mock('../../services/api', () => ({
  modelsApi: {
    list: vi.fn().mockResolvedValue({ models: [] }),
  },
}));

describe('MessageInput attachments', () => {
  it('tells users attached files stay in the Knowledge Vault', () => {
    render(<MessageInput onSend={vi.fn()} onAttach={vi.fn()} />);
    expect(
      screen.getByText(
        'Attached files are saved to the Knowledge Vault and remain there if this conversation is deleted.',
      ),
    ).toBeInTheDocument();
  });

  it('shows an attach button that opens the file picker', async () => {
    const user = userEvent.setup();
    render(<MessageInput onSend={vi.fn()} onAttach={vi.fn()} />);
    const attach = screen.getByRole('button', { name: 'Attach file' });
    expect(attach).toBeInTheDocument();
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const clickSpy = vi.spyOn(input, 'click');
    await user.click(attach);
    expect(clickSpy).toHaveBeenCalled();
  });

  it('calls onAttach with the chosen file', async () => {
    const onAttach = vi.fn().mockResolvedValue(undefined);
    render(<MessageInput onSend={vi.fn()} onAttach={onAttach} />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(['hello'], 'notes.txt', { type: 'text/plain' });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(onAttach).toHaveBeenCalledWith([file]));
  });

  it('mentions vision only while reading an image or PDF', async () => {
    const { unmount } = render(<PendingAttach />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(['hello'], 'notes.txt', { type: 'text/plain' })] },
    });
    expect(await screen.findByText('Reading file…')).toBeInTheDocument();
    expect(screen.queryByText(/vision/i)).not.toBeInTheDocument();
    unmount();

    render(<PendingAttach />);
    fireEvent.change(document.querySelector('input[type="file"]') as HTMLInputElement, {
      target: { files: [new File(['img'], 'shot.png', { type: 'image/png' })] },
    });
    expect(
      await screen.findByText('Reading file… vision can take about a minute on first use.'),
    ).toBeInTheDocument();
  });

  it('shows an attach error from the parent', () => {
    render(
      <MessageInput
        onSend={vi.fn()}
        onAttach={vi.fn()}
        attachError="Vision model is unreachable at the configured URL."
      />,
    );
    expect(screen.getByText(/Vision model is unreachable/)).toBeInTheDocument();
  });

  it('drops a file through onAttach', async () => {
    const onAttach = vi.fn().mockResolvedValue(undefined);
    render(<MessageInput onSend={vi.fn()} onAttach={onAttach} />);
    const file = new File(['drop'], 'scan.pdf', { type: 'application/pdf' });
    const dropTarget = screen.getByRole('textbox').parentElement as HTMLElement;
    fireEvent.drop(dropTarget, { dataTransfer: { files: [file] } });
    await waitFor(() => expect(onAttach).toHaveBeenCalledWith([file]));
  });

  it('pastes an image file through onAttach', async () => {
    const onAttach = vi.fn().mockResolvedValue(undefined);
    render(<MessageInput onSend={vi.fn()} onAttach={onAttach} />);
    const file = new File(['img'], 'paste.png', { type: 'image/png' });
    const textarea = screen.getByRole('textbox');
    fireEvent.paste(textarea, {
      clipboardData: {
        files: [file],
        items: [{ kind: 'file', type: 'image/png', getAsFile: () => file }],
      },
    });
    await waitFor(() => expect(onAttach).toHaveBeenCalledWith([file]));
  });
});
