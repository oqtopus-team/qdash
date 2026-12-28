import { useCallback, useEffect, useRef, useState } from "react";

/**
 * A "copied" flag that resets itself after `durationMs`. Repeated copies restart the timer,
 * and unmounting cancels it; a copy that settles after unmounting is ignored.
 */
export function useCopiedFeedback(durationMs = 2000): {
  copied: boolean;
  markCopied: () => void;
  resetCopied: () => void;
} {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const mountedRef = useRef(false);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);

  const markCopied = useCallback(() => {
    if (!mountedRef.current) return;
    clearTimer();
    setCopied(true);
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      setCopied(false);
    }, durationMs);
  }, [clearTimer, durationMs]);

  const resetCopied = useCallback(() => {
    if (!mountedRef.current) return;
    clearTimer();
    setCopied(false);
  }, [clearTimer]);

  useEffect(() => {
    // Set here, not only initially: StrictMode runs the cleanup and then the effect again.
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearTimer();
    };
  }, [clearTimer]);

  return { copied, markCopied, resetCopied };
}
