import { ReactNode, useCallback, useEffect, useState } from "react";
import { ApiError } from "./api";

export function useLoad<T>(load: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const reload = useCallback(() => {
    setLoading(true);
    load()
      .then((d) => {
        setData(d);
        setError("");
      })
      .catch((e: unknown) => setError(e instanceof ApiError || e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(reload, [reload]);
  return { data, error, loading, reload, setData };
}

export function Notice({ kind = "info", children }: { kind?: "info" | "error" | "ok" | "warn"; children: ReactNode }) {
  return <div className={`notice notice-${kind}`} role={kind === "error" ? "alert" : "status"}>{children}</div>;
}

export function Score({ match, pre }: { match: number | null; pre: number | null }) {
  const value = match ?? pre;
  if (value === null || value === undefined) return <span className="score muted">-</span>;
  const band = value >= 80 ? "high" : value >= 65 ? "mid" : "low";
  return (
    <span className={`score score-${band}`} title={match === null ? "Estimated from keywords; Claude has not read it yet" : "Claude's match score"}>
      {value}
      {match === null ? "~" : ""}
    </span>
  );
}

const SOURCE_LABELS: Record<string, string> = { linkedin: "LinkedIn", naukri: "Naukri", manual: "Added by you" };

export function Source({ source }: { source: string | null }) {
  if (!source) return null;
  return <span className={`badge badge-${source}`}>{SOURCE_LABELS[source] || source}</span>;
}

export function Copy({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-small"
      onClick={() => {
        navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        });
      }}
    >
      {done ? "Copied" : label}
    </button>
  );
}

export function Command({ text }: { text: string }) {
  return (
    <div className="command">
      <code>{text}</code>
      <Copy text={text} />
    </div>
  );
}

export function day(value: string | null | undefined): string {
  return value ? value.slice(0, 10) : "";
}

export function safeLink(url: string | null | undefined): string | undefined {
  return url && /^https?:\/\//i.test(url) ? url : undefined;
}
