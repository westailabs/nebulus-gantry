/** Matches ``MAX_UPLOAD_BYTES`` in ``backend/routers/documents.py``. */
export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024;

export const UPLOAD_TOO_LARGE_MESSAGE = 'File too large. Maximum size is 25MB.';

export function isUploadTooLarge(size: number): boolean {
  return size > MAX_UPLOAD_BYTES;
}

export function uploadTooLargeMessage(name: string): string {
  return `${name}: ${UPLOAD_TOO_LARGE_MESSAGE}`;
}
