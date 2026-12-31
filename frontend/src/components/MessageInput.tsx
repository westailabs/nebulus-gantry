import { useState, useRef, useEffect, useCallback } from 'react';
import type { KeyboardEvent, ChangeEvent, ClipboardEvent, DragEvent } from 'react';
import { modelsApi } from '../services/api';
import type { Model } from '../types/api';
import { useChatStore } from '../stores/chatStore';
import { useHideDevChrome } from '../stores/configStore';

export const CHAT_ATTACH_ACCEPT =
  '.pdf,.txt,.csv,.docx,.xlsx,.pptx,.png,.jpg,.jpeg,.webp,.gif';

function mayUseVision(file: File): boolean {
  const name = file.name.toLowerCase();
  return (
    file.type.startsWith('image/')
    || file.type === 'application/pdf'
    || /\.(png|jpe?g|webp|gif|pdf)$/.test(name)
  );
}

interface MessageInputProps {
  onSend: (content: string, model?: string) => void;
  onAttach?: (files: File[]) => Promise<void> | void;
  attachedNames?: string[];
  attaching?: boolean;
  attachError?: string | null;
  disabled?: boolean;
  placeholder?: string;
}

export function MessageInput({
  onSend,
  onAttach,
  attachedNames = [],
  attaching = false,
  attachError = null,
  disabled = false,
  placeholder = 'Message Gantry...',
}: MessageInputProps) {
  const [content, setContent] = useState('');
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [models, setModels] = useState<Model[]>([]);
  const [selectedModel, setSelectedModel] = useState<string | null>(null);
  const [showModelPicker, setShowModelPicker] = useState(false);
  const modelPickerRef = useRef<HTMLDivElement>(null);
  const [dragOver, setDragOver] = useState(false);
  const [attachHint, setAttachHint] = useState('Reading file…');

  const { isModelSwitching, targetModel, setModelSwitching } = useChatStore();
  // CPA demo mode: non-admins get no model picker; the instance's loaded model is used.
  const hideModelPicker = useHideDevChrome();

  const fetchModels = useCallback(async () => {
    try {
      const data = await modelsApi.list();
      setModels(data.models);
      // Auto-select the active model, or fall back to the first available
      setSelectedModel((current) => {
        if (current || data.models.length === 0) {
          return current;
        }
        const active = data.models.find((m) => m.active);
        return active ? active.id : data.models[0].id;
      });
    } catch {
      // Non-critical
    }
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function loadModels() {
      try {
        const data = await modelsApi.list();
        if (cancelled) {
          return;
        }
        setModels(data.models);
        setSelectedModel((current) => {
          if (current || data.models.length === 0) {
            return current;
          }
          const active = data.models.find((m) => m.active);
          return active ? active.id : data.models[0].id;
        });
      } catch {
        // Non-critical
      }
    }

    void loadModels();
    return () => {
      cancelled = true;
    };
  }, []);

  // Close model picker when clicking outside
  useEffect(() => {
    function handleClickOutside(e: MouseEvent) {
      if (modelPickerRef.current && !modelPickerRef.current.contains(e.target as Node)) {
        setShowModelPicker(false);
      }
    }
    if (showModelPicker) {
      document.addEventListener('mousedown', handleClickOutside);
      return () => document.removeEventListener('mousedown', handleClickOutside);
    }
  }, [showModelPicker]);

  const activeModel = models.find((m) => m.id === selectedModel);
  const modelLabel = activeModel?.name || 'No model';

  // Auto-resize textarea based on content
  useEffect(() => {
    const textarea = textareaRef.current;
    if (textarea) {
      // Reset height to auto to get the correct scrollHeight
      textarea.style.height = 'auto';
      // Set height to scrollHeight, with min and max constraints
      const newHeight = Math.min(Math.max(textarea.scrollHeight, 44), 200);
      textarea.style.height = `${newHeight}px`;
    }
  }, [content]);

  const handleChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    setContent(e.target.value);
  };

  const handleSubmit = async () => {
    const trimmed = content.trim();
    if (trimmed && !disabled) {
      // Check if model needs switching
      // With the picker hidden (CPA demo, non-admin) send no model: the backend uses
      // the instance's configured model and never switches.
      const requestedModel = hideModelPicker ? undefined : selectedModel || undefined;
      const activeModel = models.find((m) => m.active);
      if (requestedModel && activeModel && requestedModel !== activeModel.id) {
        setModelSwitching(true, requestedModel);
      }

      onSend(trimmed, requestedModel);
      setContent('');
      // Reset textarea height after clearing
      if (textareaRef.current) {
        textareaRef.current.style.height = 'auto';
      }

      // Refresh models after a short delay to reflect the switch
      if (isModelSwitching) {
        setTimeout(() => {
          fetchModels();
          setModelSwitching(false);
        }, 1000);
      }
    }
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Submit on Enter, allow Shift+Enter for newline
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const submitFiles = async (files: FileList | File[] | null) => {
    if (!onAttach || !files || files.length === 0 || attaching || disabled) {
      return;
    }
    const batch = Array.from(files);
    setAttachHint(
      batch.some(mayUseVision)
        ? 'Reading file… vision can take about a minute on first use.'
        : 'Reading file…'
    );
    await onAttach(batch);
  };

  const handleFileChange = async (e: ChangeEvent<HTMLInputElement>) => {
    await submitFiles(e.target.files);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handlePaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    if (!onAttach) return;
    const files = e.clipboardData?.files;
    if (files && files.length > 0) {
      e.preventDefault();
      void submitFiles(files);
      return;
    }
    const items = e.clipboardData?.items;
    if (!items) return;
    const pasted: File[] = [];
    for (const item of Array.from(items)) {
      if (item.kind === 'file') {
        const file = item.getAsFile();
        if (file) pasted.push(file);
      }
    }
    if (pasted.length > 0) {
      e.preventDefault();
      void submitFiles(pasted);
    }
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    if (!onAttach) return;
    e.preventDefault();
    setDragOver(false);
    void submitFiles(e.dataTransfer.files);
  };

  const canSubmit = content.trim().length > 0 && !disabled && !attaching;

  return (
    <div className="p-3 sm:p-4 border-t border-gray-700">
      <div className="max-w-3xl mx-auto">
        {/* Model selector (hidden for non-admins in CPA demo mode) */}
        {!hideModelPicker && (
          <div className="relative mb-2" ref={modelPickerRef}>
            <button
              onClick={() => setShowModelPicker(!showModelPicker)}
              className="flex items-center gap-1.5 px-2.5 py-1 text-xs text-gray-400 hover:text-gray-200 rounded-md hover:bg-gray-700/50 transition-colors"
              title="Select model"
            >
              <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9.75 17L9 20l-1 1h8l-1-1-.75-3M3 13h18M5 17h14a2 2 0 002-2V5a2 2 0 00-2-2H5a2 2 0 00-2 2v10a2 2 0 002 2z" />
              </svg>
              <span className="font-mono truncate max-w-[200px]">{modelLabel}</span>
              <svg className={`w-3 h-3 transition-transform ${showModelPicker ? 'rotate-180' : ''}`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
              </svg>
            </button>
            {showModelPicker && models.length > 0 && (
              <div className="absolute bottom-full left-0 mb-1 w-72 bg-gray-800 border border-gray-600 rounded-lg shadow-xl z-50 py-1 max-h-48 overflow-y-auto">
                {models.map((m) => (
                  <button
                    key={m.id}
                    onClick={() => {
                      setSelectedModel(m.id);
                      setShowModelPicker(false);
                    }}
                    className={`w-full text-left px-3 py-2 text-sm transition-colors ${m.id === selectedModel
                        ? 'bg-blue-500/15 text-blue-400'
                        : 'text-gray-300 hover:bg-gray-700'
                      }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-xs truncate">{m.name}</span>
                      {m.active && (
                        <span className="text-[10px] text-green-400 bg-green-500/10 px-1.5 py-0.5 rounded">loaded</span>
                      )}
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {onAttach && (
          <p className="mb-2 text-xs text-gray-400">
            Attached files are saved to the Knowledge Vault and remain there if this conversation is deleted.
          </p>
        )}
        {attachedNames.length > 0 && (
          <div className="mb-2 flex flex-wrap gap-1.5">
            {attachedNames.map((name) => (
              <span
                key={name}
                className="px-2 py-0.5 text-xs rounded-full bg-blue-500/15 text-blue-300 border border-blue-500/30"
              >
                {name}
              </span>
            ))}
          </div>
        )}
        {attaching && (
          <div className="mb-2 text-xs text-yellow-500/90">
            {attachHint}
          </div>
        )}
        {attachError && (
          <div className="mb-2 text-xs text-red-300 whitespace-pre-line" role="alert">
            {attachError}
          </div>
        )}
        <div
          className={`flex items-end gap-2 sm:gap-3 bg-gray-700 rounded-xl px-3 sm:px-4 py-2.5 sm:py-3 focus-within:ring-2 focus-within:ring-blue-500/50 transition-shadow duration-200 ${
            dragOver ? 'ring-2 ring-blue-400' : ''
          }`}
          onDragOver={(e) => {
            if (!onAttach) return;
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={handleDrop}
        >
          {onAttach && (
            <>
              <input
                ref={fileInputRef}
                type="file"
                accept={CHAT_ATTACH_ACCEPT}
                className="hidden"
                onChange={handleFileChange}
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={disabled || attaching}
                className="p-2 rounded-lg text-gray-300 hover:text-white hover:bg-gray-600/60 disabled:text-gray-500 disabled:cursor-not-allowed"
                aria-label="Attach file"
                title="Attach a document or image"
              >
                <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M15.172 7l-6.586 6.586a2 2 0 102.828 2.828l6.414-6.586a4 4 0 00-5.656-5.656l-6.415 6.585a6 6 0 108.486 8.486L20.5 13"
                  />
                </svg>
              </button>
            </>
          )}
          <textarea
            ref={textareaRef}
            value={content}
            onChange={handleChange}
            onKeyDown={handleKeyDown}
            onPaste={handlePaste}
            placeholder={placeholder}
            disabled={disabled || attaching}
            rows={1}
            className="flex-1 bg-transparent text-gray-100 placeholder-gray-400 outline-none text-sm resize-none leading-relaxed min-h-[22px] max-h-[200px] disabled:text-gray-500 disabled:cursor-not-allowed"
            style={{ height: 'auto' }}
          />
          <button
            onClick={handleSubmit}
            disabled={!canSubmit}
            className={`p-2 rounded-lg transition-all duration-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50 ${canSubmit
                ? 'text-white bg-blue-600 hover:bg-blue-500 active:scale-95'
                : 'text-gray-500 cursor-not-allowed'
              }`}
            aria-label="Send message"
          >
            <svg
              className="w-5 h-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M5 10l7-7m0 0l7 7m-7-7v18"
              />
            </svg>
          </button>
        </div>
        {isModelSwitching && targetModel && (
          <div className="mt-2 text-center text-xs text-yellow-500/80 flex items-center justify-center gap-2">
            <svg className="w-3.5 h-3.5 animate-spin" fill="none" viewBox="0 0 24 24">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
            </svg>
            <span>Switching to {targetModel}... (this may take 5-30 seconds)</span>
          </div>
        )}
        {disabled && !isModelSwitching && (
          <div className="mt-2 text-center text-xs text-gray-500">
            Generating response...
          </div>
        )}
      </div>
    </div>
  );
}
