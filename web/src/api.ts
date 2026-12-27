export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export interface Profile {
  name: string;
  email: string | null;
  diet: Diet;
  allergens: string[];
  budget: number | null;
  address: string;
  city: string;
}

export interface CartLine {
  dish_id: string;
  name: string;
  unit_price: number;
  quantity: number;
  line_total: number;
  veg_type: "veg" | "egg" | "nonveg";
  problems: string[];
}

export interface Cart {
  restaurant_name: string | null;
  items: CartLine[];
  total: number;
  eta_minutes: number | null;
  budget: number | null;
  over_budget: boolean;
  extra_restrictions: string[];
}

export interface Order {
  order_id: string;
  status: string;
  restaurant_name: string;
  items: { dish_id: string; name: string; quantity: number }[];
  total: number;
  delivery_address: string;
  eta_minutes: number;
  placed_at: string;
  cancellable: boolean;
  events: { status: string; at: string }[];
}

export interface Option {
  dish_id: string;
  name: string;
  price: number;
  restaurant: string;
}

export interface Options {
  cities: Record<string, string[]>;
  allergens: string[];
}

export interface TokenInfo {
  id: string;
  label: string;
  expires_at: string;
}

export type ReplyKind =
  | "message"
  | "question"
  | "preview"
  | "second_confirmation"
  | "order_placed"
  | "error";

export type ChatEvent =
  | { type: "session"; session_id: string }
  | { type: "decision"; move: string; why: string }
  | { type: "text"; delta: string }
  | { type: "tool_call"; id: number; name: string; args: Record<string, unknown> }
  | { type: "tool_result"; id: number; ok: boolean; summary: string; ms: number }
  | { type: "guard"; code: string; message: string }
  | { type: "cart"; cart: Cart }
  | { type: "preview"; preview: unknown }
  | { type: "order"; order: Order }
  | { type: "message"; text: string; kind: ReplyKind; options: Option[] }
  | { type: "done"; tool_calls: number; latency_ms: number };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function failure(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => null);
  const detail = body?.error?.message ?? body?.detail?.[0]?.msg;
  return new ApiError(detail ?? "Something went wrong. Try again.", response.status);
}

export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw await failure(response);
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Read `data:` lines from a server-sent event response. */
async function* events<T>(response: Response): AsyncGenerator<T> {
  if (!response.ok || !response.body) throw await failure(response);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      if (block.startsWith("data: ")) yield JSON.parse(block.slice(6)) as T;
    }
  }
}

export async function* chat(message: string, sessionId: string | null): AsyncGenerator<ChatEvent> {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, session_id: sessionId }),
  });
  yield* events<ChatEvent>(response);
}

/** Live order updates. EventSource reconnects by itself if the connection drops. */
export function watchOrders(onUpdate: (status: string, order: Order) => void): () => void {
  const source = new EventSource("/api/orders/stream");
  source.onmessage = (message) => {
    const { status, order } = JSON.parse(message.data) as { status: string; order: Order };
    onUpdate(status, order);
  };
  return () => source.close();
}
