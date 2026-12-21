import type { ToolCallEvent, ToolResultEvent } from "../api";

export interface TraceItem extends ToolCallEvent {
  result?: ToolResultEvent;
}

function args(a: Record<string, unknown>): string {
  const parts = Object.entries(a).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`);
  return parts.join(", ");
}

/** The tool calls behind one reply. "genie" calls are made by code (the confirmation gate,
 * probes, previews); "model" calls are the LLM's own, with limits added by Genie. */
export default function Trace({ items, live }: { items: TraceItem[]; live: boolean }) {
  if (items.length === 0) return null;
  const ms = items.reduce((t, i) => t + (i.result?.ms ?? 0), 0);
  const refused = items.filter((i) => i.result && !i.result.ok).length;
  return (
    <details className="trace" open={live}>
      <summary>
        {items.length} tool call{items.length > 1 ? "s" : ""}
        {refused > 0 && <span className="bad"> · {refused} refused</span>}
        {ms > 0 && <span className="muted"> · {ms} ms</span>}
      </summary>
      <ol>
        {items.map((i) => (
          <li key={i.id} className={i.result ? (i.result.ok ? "ok" : "fail") : "pending"}>
            <div className="trace-head">
              <code className="tool">{i.name}</code>
              <span className={`by by-${i.by}`}>{i.by === "genie" ? "Genie (code)" : "model"}</span>
              {i.result ? (
                <span className="outcome">{i.result.ok ? "✓" : i.result.outcome}</span>
              ) : (
                <span className="spinner" aria-label="running" />
              )}
            </div>
            {Object.keys(i.args).length > 0 && <div className="trace-args">{args(i.args)}</div>}
            {i.result && <div className="trace-summary">{i.result.summary}</div>}
          </li>
        ))}
      </ol>
    </details>
  );
}
