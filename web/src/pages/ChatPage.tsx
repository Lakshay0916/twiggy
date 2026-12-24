import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  api,
  ApiError,
  genieTurn,
  newThreadId,
  type Cart,
  type GenieEvent,
  type Preview,
  type Suggestions,
  type Thread,
  type Usual,
  type Usuals,
} from "../api";
import { useSession } from "../App";
import CartPanel from "../components/CartPanel";
import GroupPanel from "../components/GroupPanel";
import { Rich } from "../components/format";
import OrderTracker from "../components/OrderTracker";
import PreviewCard from "../components/PreviewCard";
import Trace, { type TraceItem } from "../components/Trace";
import { canSpeak, speak, stopSpeaking, useVoiceInput, type VoiceLang } from "../voice/speech";

interface Msg {
  key: string;
  role: "user" | "genie";
  text: string;
  trace?: TraceItem[];
  live?: boolean; // still streaming
  error?: boolean;
}

const SUGGESTIONS = [
  "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts",
  "Kuch paneer wala, 250 tak",
  "What's quick and filling for lunch?",
];

function threadKey(email: string) {
  return `genie.thread.${email}`;
}

const WEATHER_ICON = { rain: "🌧", hot: "☀️", cold: "🌥", pleasant: "⛅" } as const;

const VOICE_LANG = "genie.voice.lang";
const VOICE_SPEAK = "genie.voice.speak";

let keys = 0;
const nextKey = () => `m${++keys}`;

export default function ChatPage() {
  const { profile } = useSession();
  const [threadId, setThreadId] = useState(
    () => localStorage.getItem(threadKey(profile.email)) ?? newThreadId(),
  );
  const [messages, setMessages] = useState<Msg[]>([]);
  const [preview, setPreview] = useState<{ preview: Preview; acks: string[] } | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [usuals, setUsuals] = useState<Usual[]>([]);
  const [picks, setPicks] = useState<Suggestions | null>(null);
  const [cartFlash, setCartFlash] = useState(false);
  const [orderId, setOrderId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [unavailable, setUnavailable] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const [voiceLang, setVoiceLang] = useState<VoiceLang>(
    () => (localStorage.getItem(VOICE_LANG) as VoiceLang | null) ?? "en-IN",
  );
  const [speakOn, setSpeakOn] = useState(() => localStorage.getItem(VOICE_SPEAK) === "1");
  const speakRef = useRef(speakOn);
  speakRef.current = speakOn;

  // A new cart from Genie, or from a friend in a group order: show it with a flash.
  const showCart = useCallback((c: Cart) => {
    setCart(c);
    setCartFlash(true);
    setTimeout(() => setCartFlash(false), 700);
  }, []);

  // Restore the conversation (a refresh picks up where it left off) and the cart.
  useEffect(() => {
    localStorage.setItem(threadKey(profile.email), threadId);
    let stale = false;
    setLoading(true);
    Promise.all([
      api<Thread>(`/genie/threads/${threadId}`).catch((e) => {
        if (e instanceof ApiError && e.status === 503) setUnavailable(e.message);
        return null;
      }),
      api<Cart>("/api/cart").catch(() => null),
      api<Usuals>("/api/usuals").catch(() => null),
      api<Suggestions>("/api/suggestions").catch(() => null),
    ]).then(([thread, c, u, s]) => {
      if (stale) return;
      setCart(c);
      setUsuals(u?.usuals ?? []);
      setPicks(s);
      setMessages(thread ? thread.messages.map((m) => ({ ...m, key: nextKey() })) : []);
      setPreview(thread?.preview ? { preview: thread.preview, acks: thread.acks_needed } : null);
      setOrderId(thread?.last_order_id ?? null);
      setLoading(false);
    });
    return () => {
      stale = true;
    };
  }, [threadId, profile.email]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, preview]);

  const send = useCallback(
    async (text: string) => {
      text = text.trim();
      if (!text || busy) return;
      setInput("");
      setBusy(true);
      const reply: Msg = { key: nextKey(), role: "genie", text: "", trace: [], live: true };
      setMessages((ms) => [...ms, { key: nextKey(), role: "user", text }, reply]);

      const update = (f: (m: Msg) => Msg) =>
        setMessages((ms) => ms.map((m) => (m.key === reply.key ? f(m) : m)));
      let said = ""; // the reply's final text, to read aloud
      let failed = false;

      const onEvent = (e: GenieEvent) => {
        switch (e.event) {
          case "tool_call":
            update((m) => ({ ...m, trace: [...(m.trace ?? []), { ...e.data }] }));
            break;
          case "tool_result":
            update((m) => ({
              ...m,
              trace: (m.trace ?? []).map((t) => (t.id === e.data.id ? { ...t, result: e.data } : t)),
            }));
            break;
          case "cart":
            showCart(e.data);
            break;
          case "token":
            said += e.data.text;
            update((m) => ({ ...m, text: m.text + e.data.text }));
            break;
          case "preview":
            setPreview({ preview: e.data.preview, acks: e.data.acks_needed });
            break;
          case "order":
            setOrderId(e.data.order_id);
            setPreview(null);
            api<Cart>("/api/cart").then(setCart, () => undefined);
            break;
          case "message":
            said = e.data.text;
            update((m) => ({ ...m, text: e.data.text }));
            if (e.data.mode !== "AWAITING_CONFIRMATION") setPreview(null);
            break;
          case "error":
            failed = true;
            update((m) => ({ ...m, text: e.data.message, error: true }));
            break;
          case "done":
            update((m) => ({ ...m, live: false }));
            break;
        }
      };

      try {
        await genieTurn(text, threadId, onEvent);
      } catch (err) {
        if (err instanceof ApiError && err.status === 503) setUnavailable(err.message);
        update((m) => ({ ...m, text: (err as Error).message, error: true }));
        failed = true;
      } finally {
        update((m) => ({ ...m, live: false }));
        setBusy(false);
        inputRef.current?.focus();
        if (speakRef.current && said && !failed) speak(said);
      }
    },
    [busy, threadId, showCart],
  );

  // The mic: what it hears is sent like typed text (a spoken "yes" meets the same gate).
  const voice = useVoiceInput(voiceLang, (text) => {
    if (busy) setInput(text);
    else void send(text);
  });

  function toggleSpeak() {
    const on = !speakOn;
    setSpeakOn(on);
    localStorage.setItem(VOICE_SPEAK, on ? "1" : "0");
    if (!on) stopSpeaking();
  }

  function toggleLang() {
    const next: VoiceLang = voiceLang === "en-IN" ? "hi-IN" : "en-IN";
    setVoiceLang(next);
    localStorage.setItem(VOICE_LANG, next);
  }

  function newChat() {
    setThreadId(newThreadId());
    setPreview(null);
  }

  const incomplete = !profile.address;

  return (
    <div className="chat-layout">
      <section className="chat">
        <div className="chat-head">
          <div>
            <h2>Genie</h2>
            <span className="muted small">
              Orders only after you say yes to the summary. Your diet and allergies are always applied.
            </span>
          </div>
          <div className="head-actions">
            {canSpeak() && (
              <button
                className={`speak-toggle ${speakOn ? "on" : ""}`}
                onClick={toggleSpeak}
                aria-pressed={speakOn}
                title="Read Genie's replies aloud"
              >
                {speakOn ? "🔊 Reading replies" : "🔈 Read replies"}
              </button>
            )}
            <button onClick={newChat} disabled={busy}>
              New chat
            </button>
          </div>
        </div>

        {unavailable && <div className="banner">Genie is offline: {unavailable}</div>}
        {incomplete && (
          <div className="banner">
            Add a delivery address in your <Link to="/profile">profile</Link> so Genie can find restaurants that deliver
            to you.
          </div>
        )}

        <div className="messages">
          {loading ? (
            <div className="muted center">Loading conversation…</div>
          ) : messages.length === 0 ? (
            <div className="empty">
              {picks?.headline ? (
                <p className="opener">
                  {picks.weather && (
                    <span className="weather-badge" title="Weather from Open-Meteo">
                      {WEATHER_ICON[picks.weather.condition]} {Math.round(picks.weather.temperature_c)}°C
                    </span>
                  )}
                  {picks.headline}
                </p>
              ) : (
                <p>What are you in the mood for?</p>
              )}
              {picks && picks.suggestions.length > 0 && (
                <div className="suggestions picks">
                  {picks.suggestions.slice(0, 3).map((s) => (
                    <button
                      key={s.dish.id}
                      className="pick"
                      title={s.reasons.join(" · ")}
                      onClick={() => void send(`Get me ${s.dish.name} from ${s.restaurant_name}`)}
                      disabled={busy || !!unavailable}
                    >
                      {s.dish.name} <span className="muted">· {s.restaurant_name} · {s.dish.price_display}</span>
                    </button>
                  ))}
                </div>
              )}
              {usuals.length > 0 && (
                <div className="suggestions usuals">
                  {usuals.map((u) => (
                    <button
                      key={u.restaurant_id + u.items.map((i) => i.dish_id).join()}
                      className="usual"
                      title={`Ordered ${u.times_ordered} times`}
                      onClick={() => void send(`Get me my usual from ${u.restaurant_name}`)}
                      disabled={busy || !!unavailable}
                    >
                      <span className="usual-tag">🔁 Your usual</span> from {u.restaurant_name}:{" "}
                      {u.items.map((i) => `${i.qty} × ${i.name}`).join(", ")} · {u.total_display}
                    </button>
                  ))}
                </div>
              )}
              <div className="suggestions">
                {SUGGESTIONS.map((s) => (
                  <button key={s} onClick={() => void send(s)} disabled={busy || !!unavailable}>
                    {s}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((m) => (
              <div key={m.key} className={`msg ${m.role} ${m.error ? "err" : ""}`}>
                {m.role === "genie" && m.trace && <Trace items={m.trace} live={!!m.live} />}
                {m.text ? (
                  <div className="bubble">
                    <Rich text={m.text} />
                  </div>
                ) : (
                  m.live && (
                    <div className="bubble typing">
                      <span />
                      <span />
                      <span />
                    </div>
                  )
                )}
              </div>
            ))
          )}
          {preview && (
            <PreviewCard
              preview={preview.preview}
              acks={preview.acks}
              busy={busy}
              onConfirm={() => void send("yes")}
              onDecline={() => void send("no")}
              onEdit={() => inputRef.current?.focus()}
            />
          )}
          <div ref={endRef} />
        </div>

        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            void send(input);
          }}
        >
          <button
            type="button"
            className={`mic ${voice.listening ? "listening" : ""}`}
            onClick={voice.listening ? voice.stop : voice.start}
            disabled={!voice.supported || busy || loading || !!unavailable}
            aria-label={voice.listening ? "Stop listening" : "Speak to Genie"}
            title={voice.supported ? (voice.listening ? "Stop listening" : "Speak to Genie") : "Voice input isn't supported in this browser"}
          >
            {voice.listening ? "■" : "🎤"}
          </button>
          <button
            type="button"
            className="voice-lang"
            onClick={toggleLang}
            disabled={!voice.supported || voice.listening}
            aria-label={`Voice language: ${voiceLang === "en-IN" ? "English" : "Hindi"}`}
            title="Language the mic listens for: English (India) or Hindi"
          >
            {voiceLang === "en-IN" ? "EN" : "हिं"}
          </button>
          <textarea
            ref={inputRef}
            rows={1}
            value={voice.listening ? voice.interim : input}
            readOnly={voice.listening}
            placeholder={
              voice.listening
                ? "Listening…"
                : preview
                  ? 'Say "yes" to order, or tell Genie what to change…'
                  : "Ask Genie for food…"
            }
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send(input);
              }
            }}
            maxLength={2000}
            disabled={!!unavailable}
            autoFocus
          />
          <button className="primary" disabled={busy || !input.trim() || !!unavailable || voice.listening}>
            {busy ? "…" : "Send"}
          </button>
        </form>
        {voice.error ? (
          <div className="voice-note err" role="alert">
            {voice.error}
          </div>
        ) : (
          !voice.supported && (
            <div className="voice-note">Voice input needs Chrome, Edge or Safari. You can still type here.</div>
          )
        )}
      </section>

      <aside className="side">
        <CartPanel cart={cart} flash={cartFlash} />
        <GroupPanel cart={cart} onCart={showCart} />
        {orderId && <OrderTracker orderId={orderId} />}
      </aside>
    </div>
  );
}
