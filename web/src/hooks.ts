import { useCallback, useEffect, useState } from "react";
import { api, message } from "./api";
export function useResource<T>(
  path: string,
  refresh = 0,
  backgroundRefresh = false,
) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [retryKey, setRetryKey] = useState(0);
  useEffect(() => {
    if (!path) {
      setData(null);
      setError("");
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    if (!backgroundRefresh) setLoading(true);
    setError("");
    api<T>(path, undefined, controller.signal)
      .then(setData)
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [path, refresh, retryKey, backgroundRefresh]);
  const retry = useCallback(() => setRetryKey((k) => k + 1), []);
  return { data, error, loading, retry };
}
