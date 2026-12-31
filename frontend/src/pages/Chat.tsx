import { useEffect, useState, useCallback, useRef } from 'react';
import { Sidebar } from '../components/Sidebar';
import { MessageList } from '../components/MessageList';
import { MessageInput } from '../components/MessageInput';
import { PersonaSelector } from '../components/PersonaSelector';
import { DocumentScopeSelector } from '../components/DocumentScopeSelector';
import { SituationMap } from '../components/SituationMap';
import { NotificationBlock } from '../components/NotificationBlock';
import { ExportActions } from '../components/ExportActions';
import { useChatStore } from '../stores/chatStore';
import { useAuthStore } from '../stores/authStore';
import { isUploadTooLarge, uploadTooLargeMessage } from '../utils/uploadLimit';
import { useDispatchStore } from '../stores/dispatchStore';
import { useConfigStore, useHideDevChrome } from '../stores/configStore';
import { quickPromptsFor } from '../demo/quickPrompts';
import { chatApi, dispatchApi, documentApi } from '../services/api';
import type { Citation, Message, MessageMeta, Conversation, Persona, DocumentScope } from '../types/api';

const OVERLORD_ROUTING_ENABLED = false; // Direct LLM mode for appliance


async function removeUntouchedEmptyConversation(snapshot: Conversation): Promise<void> {
  if (!useAuthStore.getState().user) {
    return;
  }
  const result = await chatApi.deleteConversationIfEmpty(snapshot.id, {
    title: snapshot.title,
    pinned: snapshot.pinned,
    persona_id: snapshot.persona_id,
    document_scope: snapshot.document_scope,
    updated_at: snapshot.updated_at,
  });
  if (!result.deleted) {
    return;
  }
  useChatStore.setState((state) => ({
    conversations: state.conversations.filter((conversation) => conversation.id !== snapshot.id),
    currentConversationId:
      state.currentConversationId === snapshot.id ? null : state.currentConversationId,
  }));
}


export function Chat() {
  const { currentConversationId, updateConversationTitle, createConversation, setModelSwitching } = useChatStore();
  const { sidebarOpen, toggleSidebar, addEvent, clearEvents, events } = useDispatchStore();
  // CPA demo mode: non-admins never see the Situation Map (Halt All, Daily Budget).
  const hideDevChrome = useHideDevChrome();
  const [messages, setMessages] = useState<Message[]>([]);
  const [currentConversation, setCurrentConversation] = useState<Conversation | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isSending, setIsSending] = useState(false);
  // Temp id of the streamed assistant placeholder until it is replaced by the saved message.
  const [unsavedAssistantId, setUnsavedAssistantId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attaching, setAttaching] = useState(false);
  const [attachError, setAttachError] = useState<string | null>(null);
  const [attachedNames, setAttachedNames] = useState<string[]>([]);
  const pendingMessageRef = useRef<{ content: string; model?: string } | null>(null);
  const previousConversationIdRef = useRef<number | null>(currentConversationId);
  const keepAttachErrorRef = useRef(false);
  const preserveWelcomeAttachErrorRef = useRef(false);
  const newChatNonce = useChatStore((state) => state.newChatNonce);
  const seenNewChatNonceRef = useRef<number | null>(null);

  // Clear dispatch events when conversation changes
  useEffect(() => {
    clearEvents();
  }, [currentConversationId, clearEvents]);

  // A restored page (browser back / bfcache) must not keep an old upload error.
  useEffect(() => {
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) {
        return;
      }
      keepAttachErrorRef.current = false;
      preserveWelcomeAttachErrorRef.current = false;
      setAttachError(null);
    };
    window.addEventListener('pageshow', onPageShow);
    return () => window.removeEventListener('pageshow', onPageShow);
  }, []);

  // New Thread clears a leftover welcome-screen upload error even if the
  // conversation id does not change.
  useEffect(() => {
    if (seenNewChatNonceRef.current === null) {
      seenNewChatNonceRef.current = newChatNonce;
      return;
    }
    if (seenNewChatNonceRef.current === newChatNonce) {
      return;
    }
    seenNewChatNonceRef.current = newChatNonce;
    keepAttachErrorRef.current = false;
    preserveWelcomeAttachErrorRef.current = false;
    setAttachError(null);
  }, [newChatNonce]);

  // Fetch messages when conversation changes
  useEffect(() => {
    const previousId = previousConversationIdRef.current;
    previousConversationIdRef.current = currentConversationId;
    // Keep chips when a welcome-screen attach creates the first conversation.
    // Keep the upload error only for the cleanup that returns to the welcome screen.
    // Any later return to the welcome screen clears a stale attach error.
    if (previousId !== currentConversationId) {
      setAttachedNames([]);
      // Leaving the welcome screen always drops a leftover upload error.
      // Returning to it keeps the error only for the attempt that just failed.
      if (currentConversationId != null || !keepAttachErrorRef.current) {
        setAttachError(null);
        keepAttachErrorRef.current = false;
        preserveWelcomeAttachErrorRef.current = false;
      }
    }

    if (!currentConversationId) {
      setMessages([]);
      setCurrentConversation(null);
      setAttachedNames([]);
      if (!keepAttachErrorRef.current) {
        setAttachError(null);
      }
      keepAttachErrorRef.current = false;
      return;
    }

    const fetchMessages = async () => {
      setIsLoading(true);
      setError(null);
      try {
        const data = await chatApi.getConversation(currentConversationId);
        setMessages(data.messages);
        setCurrentConversation(data.conversation);
      } catch (err) {
        setError((err as Error).message);
        setMessages([]);
        setCurrentConversation(null);
      } finally {
        setIsLoading(false);
      }
    };

    fetchMessages();
  }, [currentConversationId]);

  // Handle document scope change
  const handleScopeChange = useCallback((scope: DocumentScope[] | null) => {
    setCurrentConversation((prev) =>
      prev
        ? { ...prev, document_scope: scope ? JSON.stringify(scope) : null }
        : prev
    );
  }, []);

  // Handle persona change
  const handlePersonaChange = useCallback((persona: Persona | null) => {
    setCurrentConversation((prev) =>
      prev
        ? {
          ...prev,
          persona_id: persona?.id ?? null,
          persona_name: persona?.name ?? null,
        }
        : null
    );
  }, []);

  // Handle sending a message with streaming response
  const handleSendMessage = useCallback(
    async (content: string, model?: string) => {
      if (!currentConversationId || isSending) return;

      setIsSending(true);
      setError(null);
      clearEvents();

      // Create a temporary ID for the user message (will be replaced after refresh)
      const tempUserMessageId = Date.now();
      const tempAssistantMessageId = tempUserMessageId + 1;

      // Add user message immediately to the UI
      const userMessage: Message = {
        id: tempUserMessageId,
        conversation_id: currentConversationId,
        role: 'user',
        content,
        created_at: new Date().toISOString(),
      };

      // Add placeholder assistant message for streaming
      const assistantMessage: Message = {
        id: tempAssistantMessageId,
        conversation_id: currentConversationId,
        role: 'assistant',
        content: '',
        created_at: new Date().toISOString(),
      };

      setMessages((prev) => [...prev, userMessage, assistantMessage]);
      setUnsavedAssistantId(tempAssistantMessageId);

      try {
        let fullContent = '';
        let streamMeta: MessageMeta | undefined;
        let streamSources: Citation[] | undefined;

        if (OVERLORD_ROUTING_ENABLED) {
          // Dispatch mode: route through Overlord
          const history = messages.map((m) => ({ role: m.role, content: m.content }));
          for await (const event of dispatchApi.sendMessage({
            user_message: content,
            conversation_history: history,
            role: 'default',
          })) {
            if (event.type === 'content') {
              fullContent += event.content;
              setMessages((prev) =>
                prev.map((msg) =>
                  msg.id === tempAssistantMessageId
                    ? { ...msg, content: fullContent }
                    : msg
                )
              );
            } else if (event.type === 'error') {
              setError(event.content);
              addEvent(event);
            } else {
              // Route non-content events to dispatch store for sidebar + inline rendering
              addEvent(event);
            }
          }
        } else {
          // Direct LLM streaming via SSE
          for await (const event of chatApi.sendMessage(
            currentConversationId,
            content,
            model
          )) {
            if (event.type === 'content') {
              fullContent += event.content;
              setMessages((prev) =>
                prev.map((msg) =>
                  msg.id === tempAssistantMessageId
                    ? { ...msg, content: fullContent }
                    : msg
                )
              );
            } else if (event.type === 'replace') {
              fullContent = event.content;
              setMessages((prev) =>
                prev.map((msg) =>
                  msg.id === tempAssistantMessageId
                    ? { ...msg, content: fullContent }
                    : msg
                )
              );
            } else if (event.type === 'sources') {
              streamSources = event.sources;
              setMessages((prev) =>
                prev.map((msg) =>
                  msg.id === tempAssistantMessageId
                    ? { ...msg, sources: event.sources }
                    : msg
                )
              );
            } else if (event.type === 'done') {
              streamMeta = event.meta;
              if (event.meta.sources) streamSources = event.meta.sources;
            }
          }
        }

        // Apply final content and metadata from done event
        setMessages((prev) =>
          prev.map((msg) =>
            msg.id === tempAssistantMessageId
              ? { ...msg, content: fullContent, meta: streamMeta, sources: streamSources }
              : msg
          )
        );

        // Update conversation title if this was the first message
        // The backend should have auto-generated a title
        if (messages.length === 0) {
          // Fetch the updated conversation to get the new title
          try {
            const data = await chatApi.getConversation(currentConversationId);
            if (data.conversation.title !== 'New Thread') {
              updateConversationTitle(
                currentConversationId,
                data.conversation.title
              );
            }
            // Also refresh messages to get proper IDs
            setMessages(data.messages);
            setUnsavedAssistantId(null);
          } catch {
            // Silently fail on title update - not critical
          }
        } else {
          // Refresh messages to get proper IDs from the database
          try {
            const data = await chatApi.getConversation(currentConversationId);
            setMessages(data.messages);
            setUnsavedAssistantId(null);
          } catch {
            // Keep the streamed content if refresh fails (the placeholder stays marked unsaved)
          }
        }
      } catch (err) {
        setError((err as Error).message);
        setUnsavedAssistantId(null);
        // Remove the placeholder messages on error
        setMessages((prev) =>
          prev.filter(
            (msg) =>
              msg.id !== tempUserMessageId && msg.id !== tempAssistantMessageId
          )
        );
      } finally {
        setIsSending(false);
        // Clear model switching state after streaming completes
        setModelSwitching(false);
      }
    },
    [currentConversationId, isSending, messages.length, updateConversationTitle, setModelSwitching, clearEvents, addEvent]
  );

  // Auto-send pending message when a conversation is created from the welcome screen
  useEffect(() => {
    if (currentConversationId && pendingMessageRef.current) {
      const { content, model } = pendingMessageRef.current;
      pendingMessageRef.current = null;
      handleSendMessage(content, model);
    }
  }, [currentConversationId, handleSendMessage]);

  const parseScope = (raw: string | null): DocumentScope[] => {
    if (!raw) return [];
    try {
      const parsed = JSON.parse(raw) as DocumentScope[];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  };

  const handleAttach = useCallback(
    async (files: File[]) => {
      const oversized = files.filter((file) => isUploadTooLarge(file.size));
      const accepted = files.filter((file) => !isUploadTooLarge(file.size));
      const sizeError = oversized.map((file) => uploadTooLargeMessage(file.name)).join('\n');
      if (accepted.length === 0) {
        setAttachError(sizeError || null);
        return;
      }
      setAttachError(sizeError || null);
      setAttaching(true);
      const createdForAttempt = currentConversationId == null;
      let createdSnapshot: Conversation | null = null;
      let conversationId = currentConversationId;
      if (!conversationId) {
        try {
          conversationId = await createConversation();
          createdSnapshot = useChatStore.getState().conversations.find(
            (conversation) => conversation.id === conversationId
          ) ?? null;
        } catch (err) {
          const message = (err as Error).message || 'Could not attach the file.';
          const skipped = accepted.map((file) => file.name).join(', ');
          setAttachError(
            skipped ? `${message}\nNot uploaded: ${skipped}` : message
          );
          setAttaching(false);
          return;
        }
      }
      const failures: string[] = [];
      let attachedAny = false;
      for (const file of accepted) {
        try {
          const uploaded = await documentApi.uploadDocument(file);
          const latest = await chatApi.getConversation(conversationId);
          const scope = parseScope(latest.conversation.document_scope);
          if (!scope.some((item) => item.type === 'document' && item.id === uploaded.id)) {
            scope.push({ type: 'document', id: uploaded.id });
          }
          const updated = await documentApi.setDocumentScope(conversationId, scope);
          setCurrentConversation(updated);
          setAttachedNames((prev) =>
            prev.includes(uploaded.filename) ? prev : [...prev, uploaded.filename]
          );
          attachedAny = true;
        } catch (err) {
          const message = (err as Error).message || 'Could not attach the file.';
          failures.push(`${file.name}: ${message}`);
        }
      }
      if (failures.length === 0) {
        if (sizeError) {
          setAttachError(sizeError);
        }
        setAttaching(false);
        return;
      }
      if (createdForAttempt && createdSnapshot != null && !attachedAny) {
        keepAttachErrorRef.current = true;
        preserveWelcomeAttachErrorRef.current = true;
        try {
          await removeUntouchedEmptyConversation(createdSnapshot);
        } catch {
          // Keep the original upload error if cleanup fails.
        }
        if (useChatStore.getState().currentConversationId === createdSnapshot.id) {
          keepAttachErrorRef.current = false;
          preserveWelcomeAttachErrorRef.current = false;
        }
      }
      const detail = failures.join('\n');
      setAttachError([sizeError, detail].filter(Boolean).join('\n'));
      setAttaching(false);
    },
    [currentConversationId, createConversation]
  );

  const acknowledgeWelcome = useCallback(() => {
    if (preserveWelcomeAttachErrorRef.current) {
      preserveWelcomeAttachErrorRef.current = false;
      return;
    }
    setAttachError(null);
  }, []);

  const clearWelcomeError = useCallback(() => {
    if (preserveWelcomeAttachErrorRef.current || keepAttachErrorRef.current) {
      return;
    }
    setAttachError(null);
  }, []);

  // Handle sending from the welcome screen — create conversation first, then send
  const handleWelcomeSend = useCallback(
    async (content: string, model?: string) => {
      pendingMessageRef.current = { content, model };
      try {
        await createConversation();
      } catch {
        pendingMessageRef.current = null;
      }
    },
    [createConversation]
  );

  // Filter non-content events for inline rendering
  const notificationEvents = events.filter(
    (e) => e.type !== 'content'
  );

  return (
    <div className="flex h-[calc(100vh-57px)]">
      {/* Sidebar with conversations */}
      <Sidebar />

      {/* Chat area */}
      <div className="flex-1 flex flex-col bg-gray-800 min-w-0">
        {currentConversationId ? (
          <>
            {/* Chat Header with Persona Selector and Situation Map toggle */}
            <div className="flex items-center justify-between px-4 py-2 border-b border-gray-700/50">
              <div className="text-sm text-gray-400 truncate">
                {currentConversation?.title || 'New Thread'}
              </div>
              <div className="flex items-center gap-2">
                <DocumentScopeSelector
                  conversationId={currentConversationId}
                  documentScope={currentConversation?.document_scope}
                  onScopeChange={handleScopeChange}
                />
                <PersonaSelector
                  conversationId={currentConversationId}
                  currentPersonaId={currentConversation?.persona_id ?? null}
                  currentPersonaName={currentConversation?.persona_name ?? null}
                  onPersonaChange={handlePersonaChange}
                />
                <ExportActions
                  conversationId={currentConversationId}
                  disabled={isSending || isLoading}
                />
                {!hideDevChrome && !sidebarOpen && (
                  <button
                    onClick={toggleSidebar}
                    className="p-1.5 text-gray-400 hover:text-gray-200 transition-colors rounded"
                    aria-label="Open situation map"
                    title="Situation Map"
                  >
                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M11 19l-7-7 7-7m8 14l-7-7 7-7" />
                    </svg>
                  </button>
                )}
              </div>
            </div>

            {/* Error display */}
            {error && (
              <div className="px-4 py-2 bg-red-900/50 text-red-200 text-sm text-center border-b border-red-800/30">
                {error}
              </div>
            )}

            {/* Inline notification blocks */}
            {notificationEvents.length > 0 && (
              <div className="border-b border-gray-700/30">
                {notificationEvents.map((event, idx) => (
                  <NotificationBlock key={idx} event={event} />
                ))}
              </div>
            )}

            {/* Messages */}
            <MessageList
              messages={messages}
              unsavedMessageId={unsavedAssistantId}
              isLoading={isLoading || (isSending && messages[messages.length - 1]?.content === '')}
            />

            {/* Message Input */}
            <MessageInput
              onSend={handleSendMessage}
              onAttach={handleAttach}
              attachedNames={attachedNames}
              attaching={attaching}
              attachError={attachError}
              disabled={isSending}
              placeholder="Message Gantry..."
            />
          </>
        ) : (
          /* Welcome screen with personalized greeting */
          <WelcomeScreen
            onSend={handleWelcomeSend}
            onAttach={handleAttach}
            attaching={attaching}
            attachError={attachError}
            attachedNames={attachedNames}
            isSending={isSending}
            onShow={acknowledgeWelcome}
            onHide={clearWelcomeError}
          />
        )}
      </div>

      {/* Situation Map sidebar */}
      {!hideDevChrome && sidebarOpen && <SituationMap />}
    </div>
  );
}

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

/** CPA demo welcome line. Exact agreed wording; no offline or compliance claims. */
const DEMO_WELCOME_SUBTITLE = 'Your data stays on your own hardware';

export function WelcomeScreen({
  onSend,
  onAttach,
  attaching = false,
  attachError = null,
  attachedNames = [],
  isSending,
  onShow,
  onHide,
}: {
  onSend: (content: string, model?: string) => void;
  onAttach?: (files: File[]) => Promise<void> | void;
  attaching?: boolean;
  attachError?: string | null;
  attachedNames?: string[];
  isSending: boolean;
  onShow?: () => void;
  onHide?: () => void;
}) {
  useEffect(() => {
    onShow?.();
    return () => onHide?.();
  }, [onShow, onHide]);
  const user = useAuthStore((state) => state.user);
  const firstName = user?.display_name?.split(' ')[0] || 'there';
  const demoMode = useConfigStore((state) => state.demoMode);
  const firmName = useConfigStore((state) => state.firmName);
  const quickPrompts = quickPromptsFor(demoMode);

  return (
    <div className="flex-1 flex flex-col">
      <div className="flex-1 flex items-center justify-center px-4">
        <div className="text-center max-w-2xl w-full">
          <div className="w-16 h-16 mx-auto mb-6 rounded-full bg-gradient-to-br from-cyan-500/20 to-violet-500/20 border border-cyan-500/30 flex items-center justify-center">
            {demoMode ? (
              <svg className="h-7 w-7 text-cyan-200" viewBox="0 0 128 128" fill="none" stroke="currentColor" strokeWidth={10} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" data-testid="welcome-mark">
                <path d="M24 72H48L62 36L78 92L90 52H108" />
              </svg>
            ) : (
              <span className="text-3xl">🏍️</span>
            )}
          </div>
          {demoMode && firmName && (
            <p className="text-sm font-medium tracking-wide text-cyan-200/90 mb-1" data-testid="demo-firm-name">
              {firmName}
            </p>
          )}
          <h2 className="text-xl sm:text-2xl font-semibold text-gray-200 mb-2">
            {getGreeting()}, {firstName}.
          </h2>
          <p className="text-gray-400 text-sm sm:text-base max-w-md mx-auto mb-8">
            {demoMode ? DEMO_WELCOME_SUBTITLE : 'Your data stays on this device. Ask me anything.'}
          </p>

          {/* Quick-start suggestions */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 max-w-lg mx-auto">
            {quickPrompts.map((item) => (
              <button
                key={item.label}
                onClick={() => onSend(item.prompt)}
                disabled={isSending}
                className="text-left px-4 py-3 rounded-xl bg-gray-700/50 border border-gray-600/50 hover:border-cyan-500/40 hover:bg-gray-700 text-sm text-gray-300 hover:text-gray-100 transition-all duration-200 disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {item.label}
              </button>
            ))}
          </div>
          {demoMode && (
            <p className="mt-8 text-xs text-gray-500">Powered by West AI Labs</p>
          )}
        </div>
      </div>

      {/* Welcome screen input */}
      <MessageInput
        onSend={onSend}
        onAttach={onAttach}
        attaching={attaching}
        attachError={attachError}
        attachedNames={attachedNames}
        disabled={isSending}
        placeholder="Message Gantry..."
      />
    </div>
  );
}
