/**
 * Stand-ins for the chat context hooks of `@/client/agent/agent`, for tests that mock that
 * module and render a chat thread: no context is read, and nothing is compacted.
 */
export const chatContextClientMocks = {
  useGetAgentChatContext: () => ({ data: undefined, refetch: () => Promise.resolve() }),
  useCompactAgentChatContext: () => ({
    mutateAsync: () => Promise.reject(new Error("not mocked")),
    isPending: false,
  }),
  useHandoffAgentChatSession: () => ({
    mutateAsync: () => Promise.reject(new Error("not mocked")),
    isPending: false,
  }),
};
