// Voice in and out, with the browser's own Web Speech API (no key, no server, nothing paid).
//
// In: SpeechRecognition (Chrome, Edge, Safari) in en-IN or hi-IN. The final transcript is
// romanized and handed to the chat's send(), exactly like typed text: a spoken "yes" reaches
// the same server-side confirmation gate (genie/confirm.py) as a typed or clicked one.
// Out: speechSynthesis reads Genie's finished replies when the user turns it on.
import { useCallback, useEffect, useRef, useState } from "react";
import { romanize, speakable } from "./text";

export type VoiceLang = "en-IN" | "hi-IN";

// The DOM lib doesn't type SpeechRecognition everywhere; only what we use.
interface RecognitionResult {
  isFinal: boolean;
  0: { transcript: string };
}
interface RecognitionEvent {
  resultIndex: number;
  results: ArrayLike<RecognitionResult>;
}
interface Recognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  maxAlternatives: number;
  onresult: ((e: RecognitionEvent) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type RecognitionCtor = new () => Recognition;

function recognitionCtor(): RecognitionCtor | null {
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export const canListen = () => typeof window !== "undefined" && recognitionCtor() !== null;
export const canSpeak = () => typeof window !== "undefined" && "speechSynthesis" in window;

const ERRORS: Record<string, string> = {
  "not-allowed": "Microphone access is blocked. Allow it from the icon in the address bar, then try again.",
  "service-not-allowed": "This browser doesn't allow speech recognition here.",
  "no-speech": "I didn't catch that. Tap the mic and try again.",
  "audio-capture": "No microphone was found.",
  network: "Speech recognition needs an internet connection.",
};

/** The mic: start() listens once; the final transcript goes to onFinal (romanized). */
export function useVoiceInput(lang: VoiceLang, onFinal: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [error, setError] = useState<string | null>(null);
  const rec = useRef<Recognition | null>(null);
  const final = useRef(onFinal);
  final.current = onFinal;

  useEffect(() => () => rec.current?.abort(), []);

  const start = useCallback(() => {
    const Ctor = recognitionCtor();
    if (!Ctor || rec.current) return;
    stopSpeaking(); // don't let the mic hear Genie's own voice
    const r = new Ctor();
    r.lang = lang;
    r.interimResults = true;
    r.continuous = false;
    r.maxAlternatives = 1;
    let heard = "";
    r.onresult = (e) => {
      let partial = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const res = e.results[i];
        if (res.isFinal) heard += res[0].transcript;
        else partial += res[0].transcript;
      }
      setInterim(romanize(heard + partial));
    };
    r.onerror = (e) => {
      if (e.error !== "aborted") setError(ERRORS[e.error] ?? `Speech recognition failed (${e.error}).`);
    };
    r.onend = () => {
      rec.current = null;
      setListening(false);
      setInterim("");
      const text = romanize(heard).trim();
      if (text) final.current(text);
    };
    setError(null);
    setInterim("");
    rec.current = r;
    setListening(true);
    try {
      r.start();
    } catch {
      rec.current = null;
      setListening(false);
      setError("Couldn't start the microphone.");
    }
  }, [lang]);

  const stop = useCallback(() => rec.current?.stop(), []);
  return { listening, interim, error, start, stop, supported: canListen() };
}

function pickVoice(): SpeechSynthesisVoice | undefined {
  // Genie writes Hinglish in Latin script, which an Indian-English voice reads best.
  const voices = window.speechSynthesis.getVoices();
  return (
    voices.find((v) => v.lang === "en-IN") ??
    voices.find((v) => v.lang.replace("_", "-").startsWith("en-IN")) ??
    voices.find((v) => v.lang.startsWith("en"))
  );
}

/** Read one reply aloud (cancelling anything still being read). */
export function speak(text: string) {
  if (!canSpeak()) return;
  const words = speakable(text);
  if (!words) return;
  window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(words);
  const voice = pickVoice();
  if (voice) u.voice = voice;
  u.lang = voice?.lang ?? "en-IN";
  window.speechSynthesis.speak(u);
}

export function stopSpeaking() {
  if (canSpeak()) window.speechSynthesis.cancel();
}
