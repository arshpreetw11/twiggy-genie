import { type FormEvent, Fragment, useEffect, useRef, useState } from "react";
import { api, type Cart, chat, type Option, type Order, type Profile, type ReplyKind } from "./api";
import { useVoice } from "./voice";

export interface Notice {
  key: string;
  text: string;
}

interface Step {
  id: number;
  name: string;
  args: Record<string, unknown>;
  ok?: boolean;
  summary?: string;
  ms?: number;
}

interface Message {
  role: "user" | "assistant" | "notice";
  text: string;
  kind?: ReplyKind;
  steps?: Step[];
  guards?: string[];
  options?: Option[];
  streaming?: boolean;
}

interface Suggestions {
  meal: string;
  cuisines: string[];
  usuals: string[];
}

const DOING: Record<string, string> = {
  search_restaurants: "Searched restaurants",
  get_menu: "Read a menu",
  add_to_cart: "Added to cart",
  update_cart_item: "Changed the cart",
  preview_order: "Checked the order",
  place_order: "Placed the order",
  track_order: "Tracked the order",
  cancel_order: "Cancelled the order",
  get_order_history: "Looked at past orders",
};

export function Chat(props: {
  user: Profile;
  notice?: Notice;
  onCart: (cart: Cart) => void;
  onOrder: (order: Order) => void;
}) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [session, setSession] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [ideas, setIdeas] = useState<Suggestions>();
  const end = useRef<HTMLDivElement>(null);
  const voice = useVoice((text) => send(text));

  useEffect(() => {
    api<Suggestions>("/suggestions").then(setIdeas);
    api<{ session_id?: string; messages: { role: "user" | "assistant"; content: string; kind?: ReplyKind }[] }>(
      "/chat/latest",
    ).then((past) => {
      if (!past.session_id) return;
      setSession(past.session_id);
      setMessages(past.messages.map((m) => ({ role: m.role, text: m.content, kind: m.kind })));
    });
  }, []);

  const notice = props.notice;
  useEffect(() => {
    if (notice) setMessages((all) => [...all, { role: "notice", text: notice.text }]);
  }, [notice]);

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [messages, busy]);

  /** Update the reply being streamed. A delivery notice may have arrived after it. */
  function patch(change: (reply: Message) => Message) {
    setMessages((all) => all.map((m) => (m.streaming ? change(m) : m)));
  }

  async function send(text: string) {
    const message = text.trim();
    if (!message || busy) return;
    setDraft("");
    setBusy(true);
    setMessages((all) => [
      ...all.map((m) => ({ ...m, options: undefined })),
      { role: "user", text: message },
      { role: "assistant", text: "", steps: [], guards: [], streaming: true },
    ]);
    try {
      for await (const event of chat(message, session)) {
        switch (event.type) {
          case "session":
            setSession(event.session_id);
            break;
          case "text":
            patch((m) => ({ ...m, text: m.text + event.delta }));
            break;
          case "tool_call":
            patch((m) => ({ ...m, text: "", steps: [...(m.steps ?? []), event] }));
            break;
          case "tool_result":
            patch((m) => ({ ...m, steps: m.steps?.map((s) => (s.id === event.id ? { ...s, ...event, name: s.name } : s)) }));
            break;
          case "guard":
            patch((m) => ({ ...m, text: "", guards: [...(m.guards ?? []), event.message] }));
            break;
          case "cart":
            props.onCart(event.cart);
            break;
          case "order":
            props.onOrder(event.order);
            break;
          case "message":
            patch((m) => ({ ...m, text: event.text, kind: event.kind, options: event.options }));
            voice.speak(event.text);
            break;
        }
      }
    } catch (problem) {
      patch((m) => ({ ...m, text: (problem as Error).message, kind: "error" }));
    } finally {
      patch((m) => ({ ...m, streaming: false }));
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    send(draft);
  }

  function restart() {
    setSession(null);
    setMessages([]);
  }

  const last = messages.findLast((m) => m.role === "assistant");
  const awaitingYes = !busy && (last?.kind === "preview" || last?.kind === "second_confirmation");

  return (
    <main className="chat">
      <div className="log" role="log" aria-live="polite" aria-busy={busy}>
        {messages.length === 0 && ideas && (
          <Welcome user={props.user} ideas={ideas} onPick={send} />
        )}
        {messages.map((m, i) => (
          <Bubble key={i} message={m} onPick={send} />
        ))}
        <div ref={end} />
      </div>
      <div className="composer">
        {awaitingYes && (
          <div className="answers">
            <button className="primary" onClick={() => send("yes")}>
              {last?.kind === "preview" ? "Yes, place it" : "Yes, I'm sure"}
            </button>
            <button onClick={() => send("no")}>Not yet</button>
          </div>
        )}
        {voice.error && <p role="alert" className="error">{voice.error}</p>}
        <form onSubmit={submit}>
          <input
            aria-label="Message Genie"
            placeholder={voice.listening ? "Listening…" : "Something spicy under ₹300, no peanuts"}
            value={voice.listening ? voice.interim : draft}
            onChange={(e) => setDraft(e.target.value)}
            maxLength={1000}
            autoFocus
          />
          {voice.supported && (
            <button type="button" aria-pressed={voice.listening} onClick={voice.toggle}>
              {voice.listening ? "Stop" : "Speak"}
            </button>
          )}
          <button className="primary" disabled={busy || !draft.trim()}>Send</button>
        </form>
        <p className="quiet under">
          {messages.length > 0 && (
            <button className="link" onClick={restart} disabled={busy}>New chat</button>
          )}
          {voice.supported && (
            <label>
              <input type="checkbox" checked={voice.speaks} onChange={(e) => voice.setSpeaking(e.target.checked)} />
              Read replies aloud
            </label>
          )}
        </p>
      </div>
    </main>
  );
}

function Welcome({ user, ideas, onPick }: { user: Profile; ideas: Suggestions; onPick: (text: string) => void }) {
  const prompts = [
    ...ideas.usuals.map((u) => `My usual ${u}`),
    ...ideas.cuisines.map((c) => `${c} for ${ideas.meal}`),
    "Kuch teekha, 300 ke andar",
  ];
  return (
    <section className="welcome">
      <h1>What would you like, {user.name.split(" ")[0]}?</h1>
      <p>Say it however you like, in English or Hinglish. Nothing is ordered until you say yes.</p>
      <div className="chips">
        {prompts.slice(0, 5).map((p) => (
          <button key={p} onClick={() => onPick(p)}>{p}</button>
        ))}
      </div>
    </section>
  );
}

function Bubble({ message, onPick }: { message: Message; onPick: (text: string) => void }) {
  if (message.role === "notice") return <p className="notice">{message.text}</p>;
  const thinking = message.streaming && !message.text;
  return (
    <article className={`bubble ${message.role} ${message.kind ?? ""}`}>
      {message.steps && message.steps.length > 0 && <Trace message={message} />}
      {thinking ? <p className="quiet">Working on it…</p> : <Markdown text={message.text} />}
      {message.options && message.options.length > 0 && !message.streaming && (
        <div className="chips">
          {message.options.map((o) => (
            <button key={o.dish_id} onClick={() => onPick(`I'll take the ${o.name}${o.restaurant && ` from ${o.restaurant}`}`)}>
              {o.name}, ₹{o.price}
            </button>
          ))}
        </div>
      )}
    </article>
  );
}

function Trace({ message }: { message: Message }) {
  const steps = message.steps ?? [];
  return (
    <details className="trace" open={message.streaming}>
      <summary>{steps.length === 1 ? "1 step" : `${steps.length} steps`}</summary>
      <ol>
        {steps.map((s) => (
          <li key={s.id} className={s.ok === false ? "failed" : ""}>
            <span>{s.ok === false ? `${s.name.replaceAll("_", " ")} refused` : (DOING[s.name] ?? s.name)}</span>
            {s.summary && <span className="quiet">{s.summary}</span>}
            <code>{describe(s)}</code>
          </li>
        ))}
        {message.guards?.map((g) => (
          <li key={g} className="failed">Safety check: {g}</li>
        ))}
      </ol>
    </details>
  );
}

function describe(step: Step): string {
  const args = Object.entries(step.args).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : v}`);
  return `${step.name}(${args.join(", ")})${step.ms === undefined ? "" : ` ${step.ms} ms`}`;
}

/** Bold, code, bullet lists and paragraphs: all that replies use. Never injects HTML. */
function Markdown({ text }: { text: string }) {
  return text.split(/\n{2,}/).map((block, i) => {
    const lines = block.split("\n");
    if (lines.every((l) => /^[-*] /.test(l))) {
      return (
        <ul key={i}>
          {lines.map((l, j) => (
            <li key={j}><Inline text={l.slice(2)} /></li>
          ))}
        </ul>
      );
    }
    return (
      <p key={i}>
        {lines.map((l, j) => (
          <Fragment key={j}>
            {j > 0 && <br />}
            <Inline text={l} />
          </Fragment>
        ))}
      </p>
    );
  });
}

function Inline({ text }: { text: string }) {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((part, i) => {
    if (part.startsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
    return part;
  });
}
