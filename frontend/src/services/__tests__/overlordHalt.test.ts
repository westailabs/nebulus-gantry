import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.stubEnv('VITE_API_URL', 'http://localhost:8000');

import { overlordApi } from '../api';

describe('overlordApi.haltAll (R1)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('creates halt preview, approves, then POSTs halt with preview body', async () => {
    const fetchMock = vi
      .fn()
      // createHaltPreview
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          preview_id: 'halt-prev-1',
          content_hash: 'hash-1',
          action_type: 'overlord.halt',
          payload: { command: 'halt' },
          expires_at: '2099-01-01T00:00:00Z',
          state: 'created',
        }),
      })
      // approvePreview
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          preview_id: 'halt-prev-1',
          content_hash: 'hash-1',
          action_type: 'overlord.halt',
          payload: { command: 'halt' },
          expires_at: '2099-01-01T00:00:00Z',
          state: 'approved',
        }),
      })
      // haltWithPreview
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          message: 'Halted: 1 task(s) cancelled',
          tasks_cancelled: 1,
          daemon_stopped: true,
        }),
      });
    global.fetch = fetchMock;

    await expect(overlordApi.haltAll(false as unknown as true)).rejects.toThrow(
      /confirm/i,
    );

    const result = await overlordApi.haltAll(true);

    expect(result.tasks_cancelled).toBe(1);
    expect(fetchMock).toHaveBeenCalledTimes(3);

    expect(fetchMock.mock.calls[0][0]).toBe(
      'http://localhost:8000/api/overlord/halt/preview',
    );
    expect(fetchMock.mock.calls[0][1]).toEqual(
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ reason: 'halt' }),
      }),
    );

    expect(fetchMock.mock.calls[1][0]).toBe(
      'http://localhost:8000/api/overlord/previews/halt-prev-1/approve',
    );
    expect(JSON.parse(fetchMock.mock.calls[1][1].body as string)).toEqual({
      content_hash: 'hash-1',
      confirm: true,
    });

    expect(fetchMock.mock.calls[2][0]).toBe(
      'http://localhost:8000/api/overlord/halt',
    );
    expect(JSON.parse(fetchMock.mock.calls[2][1].body as string)).toEqual({
      preview_id: 'halt-prev-1',
      content_hash: 'hash-1',
    });
  });
});
