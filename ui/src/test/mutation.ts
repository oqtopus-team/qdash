type Callback = (...args: unknown[]) => unknown;

interface HookOptions {
  mutation?: { onMutate?: Callback; onSuccess?: Callback };
}

/**
 * A stand-in for a generated mutation hook whose `mutate` the test controls. As in TanStack
 * Query, the hook's own callbacks run before those of the call: `onMutate` with the request, and
 * `onSuccess` when the test's `mutate` reports success.
 */
export function fakeMutate(
  mutate: (variables: unknown, callbacks: Record<string, Callback>) => void,
  options?: object,
) {
  const { onMutate, onSuccess } = (options as HookOptions | undefined)?.mutation ?? {};
  return (variables: unknown, callbacks: Record<string, Callback>) => {
    const context = onMutate?.(variables);
    mutate(variables, {
      ...callbacks,
      onSuccess: (response) => {
        onSuccess?.(response, variables, context);
        callbacks.onSuccess?.(response);
      },
    });
  };
}
