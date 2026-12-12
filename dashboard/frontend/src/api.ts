import { useCallback, useEffect, useRef, useState } from "react";

let signingIn = false;

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, {cache: "no-store", ...options});
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    if (response.status === 401 && data?.signIn && !signingIn) {
      signingIn = true;
      location.replace("/api/session?" + new URLSearchParams({next: location.pathname + location.search}));
    }
    throw new Error(data?.error ?? "The workspace could not load this data.");
  }
  return response.json() as Promise<T>;
}

export function post<T>(path: string, data: object) {
  return request<T>(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)});
}

export function useResource<T>(path?: string, interval?: number) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const active = useRef<AbortController | undefined>(undefined);

  const refresh: () => Promise<void> = useCallback(async () => {
    if (!path) return;
    active.current?.abort();
    clearTimeout(timer.current);
    const controller = new AbortController();
    active.current = controller;
    try {
      const result = await request<T>(path, {signal: controller.signal});
      if (!controller.signal.aborted) {
        setData(result);
        setError("");
      }
    } catch (problem) {
      if (!controller.signal.aborted) setError(problem instanceof Error ? problem.message : "Could not load data.");
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
        if (interval) timer.current = setTimeout(refresh, interval);
      }
    }
  }, [path, interval]);

  useEffect(() => {
    void refresh();
    return () => {
      active.current?.abort();
      clearTimeout(timer.current);
    };
  }, [refresh]);

  return { data, error, loading: Boolean(path && loading), refresh, setData };
}
