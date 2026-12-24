// Twiggy's REST API and Genie's chat stream. Same origin: the session is an httpOnly cookie,
// so the browser sends it on every request and no token is ever kept in JS.

export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";
export const DIETS: Diet[] = ["veg", "jain", "eggetarian", "nonveg"];
export const ALLERGENS = ["peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish"];

export interface Address {
  label: string;
  line: string;
  city: string;
  locality: string | null;
  lat?: number;
  lng?: number;
}

export interface Profile {
  email: string;
  diet: Diet;
  allergens: string[];
  unknown_allergens: string[];
  default_budget: number | null;
  address: Address | null;
  is_eval: boolean;
}

export interface CartItem {
  dish_id: string;
  name: string;
  qty: number;
  unit_price: number;
  line_total: number;
  line_total_display: string;
  veg_type: string;
  allergens: string[];
  spice_level: number;
  problem: string | null;
  /** a friend who added it in a group order; null when the cart's owner did */
  added_by: string | null;
}

export interface Cart {
  restaurant: { id: string; name: string; open_now: boolean; deliverable: boolean } | null;
  items: CartItem[];
  item_count: number;
  subtotal: number;
  delivery_fee: number;
  gst_included: number;
  total: number;
  total_display: string;
  eta_min: number | null;
  constraints: { max_total: number | null; max_eta_min: number | null; avoid_allergens: string[] };
  warnings: string[];
}

export interface Preview {
  confirmation_id: string;
  expires_in_sec: number;
  restaurant: { id: string; name: string };
  items: CartItem[];
  subtotal: number;
  delivery_fee: number;
  gst_included: number;
  total: number;
  total_display: string;
  eta_min: number | null;
  delivery_address: { city: string; locality: string | null; line: string };
  requires_high_value_ack: boolean;
  requires_budget_ack: boolean;
  warnings: string[];
}

export const STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"] as const;
export type Status = (typeof STATUSES)[number] | "CANCELLED";

export interface Order {
  order_id: string;
  status: Status;
  restaurant_name: string;
  items: { dish_id: string; name: string; qty: number; line_total: number }[];
  total: number;
  total_display: string;
  eta_min: number;
  placed_at: string;
  eta_remaining_min: number | null;
  cancellable: boolean;
  delivery_address: { city: string; locality: string | null; line: string };
  timeline: { status: Status; at: string; note: string }[];
}

export interface Usual {
  restaurant_id: string;
  restaurant_name: string;
  items: { dish_id: string; name: string; qty: number; unit_price: number }[];
  times_ordered: number;
  total_display: string;
  eta_min: number | null;
}

export interface Usuals {
  usuals: Usual[];
  skipped: { restaurant_name: string; dish_names: string[]; code: string; reason: string }[];
}

export interface Suggestion {
  restaurant_id: string;
  restaurant_name: string;
  dish: { id: string; name: string; price_display: string; eta_min: number | null; veg_type: string };
  reasons: string[];
}

export interface Suggestions {
  city: string;
  meal: string;
  weather: { condition: "rain" | "hot" | "cold" | "pleasant"; temperature_c: number } | null;
  headline: string | null;
  suggestions: Suggestion[];
}

export interface Dish {
  id: string;
  name: string;
  veg_type: string;
  spice_level: number;
  allergens: string[];
  price: number;
  price_display: string;
  rating: number;
  eta_min: number | null;
}

export type GroupStatus = "open" | "expired" | "placed" | "ended";

export interface Group {
  id: string;
  owner: string;
  is_owner: boolean;
  status: GroupStatus;
  restaurant_id: string;
  restaurant_name: string;
  restaurant_open: boolean;
  expires_at: string;
  members: string[];
  items: {
    dish_id: string;
    name: string;
    qty: number;
    line_total_display: string;
    added_by: string;
    mine: boolean;
    problem: string | null;
  }[];
  total: number;
  total_display: string;
  eta_min: number | null;
  version: number;
  notes: string[];
  /** only for the owner, while the group is open */
  invite_url: string | null;
}

export interface GroupMenu {
  restaurant: { id: string; name: string };
  dishes: Dish[];
  hidden_count: number;
  notes: string[];
}

/** Follow a group order live. The server ends the stream when the group closes; EventSource
 * would reconnect forever, so it is closed here once the group is no longer open. */
export function watchGroup(groupId: string, onGroup: (g: Group) => void): () => void {
  const es = new EventSource(`/api/groups/${groupId}/events`, { withCredentials: true });
  es.addEventListener("group", (e) => {
    const g = JSON.parse((e as MessageEvent<string>).data) as Group;
    onGroup(g);
    if (g.status !== "open") es.close();
  });
  return () => es.close();
}

export interface ApiToken {
  id: string;
  name: string;
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  token?: string;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code?: string,
  ) {
    super(message);
  }
}

async function errorOf(r: Response): Promise<ApiError> {
  let message = `${r.status} ${r.statusText}`;
  let code: string | undefined;
  try {
    const body = await r.json();
    if (body?.error) {
      message = [body.error.message, body.error.suggestion].filter(Boolean).join(" ");
      code = body.error.code;
    } else if (typeof body?.detail === "string") {
      message = body.detail;
    } else if (Array.isArray(body?.detail)) {
      message = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    }
  } catch {
    /* not JSON */
  }
  return new ApiError(r.status, message, code);
}

export async function api<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const r = await fetch(path, {
    method: init.method ?? "GET",
    headers: init.body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
    credentials: "same-origin",
  });
  if (!r.ok) throw await errorOf(r);
  return (r.status === 204 ? undefined : await r.json()) as T;
}

// ------------------------------------------------------------------ Genie

export interface ToolCallEvent {
  id: number;
  name: string;
  args: Record<string, unknown>;
  by: "model" | "genie";
}

export interface ToolResultEvent {
  id: number;
  name: string;
  outcome: string;
  ok: boolean;
  ms: number;
  by: "model" | "genie";
  summary: string;
}

export type GenieEvent =
  | { event: "tool_call"; data: ToolCallEvent }
  | { event: "tool_result"; data: ToolResultEvent }
  | { event: "cart"; data: Cart }
  | { event: "token"; data: { text: string } }
  | { event: "preview"; data: { preview: Preview; acks_needed: string[] } }
  | { event: "order"; data: Order }
  | { event: "message"; data: { text: string; mode: string } }
  | { event: "error"; data: { message: string } }
  | { event: "done"; data: Record<string, never> };

export interface Thread {
  thread_id: string;
  mode: string;
  messages: { role: "user" | "genie"; text: string }[];
  preview: Preview | null;
  acks_needed: string[];
  last_order_id: string | null;
}

/** One Genie turn. EventSource can't POST, so the stream is read from fetch by hand. */
export async function genieTurn(
  message: string,
  threadId: string,
  onEvent: (e: GenieEvent) => void,
): Promise<void> {
  const r = await fetch("/genie/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ message, thread_id: threadId }),
    credentials: "same-origin",
  });
  if (!r.ok || !r.body) throw await errorOf(r);

  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n?/g, "\n");
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let name = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) name = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (data.length === 0) continue; // a keep-alive comment
      onEvent({ event: name, data: JSON.parse(data.join("\n")) } as GenieEvent);
    }
  }
}

export function newThreadId(): string {
  return crypto.randomUUID();
}
