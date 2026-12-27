/** Speech in and out through the browser's Web Speech API. No audio reaches our server. */

import { useEffect, useRef, useState } from "react";

interface Recognition extends EventTarget {
  lang: string;
  interimResults: boolean;
  start(): void;
  stop(): void;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onend: (() => void) | null;
  onerror: ((e: { error: string }) => void) | null;
}

type RecognitionClass = new () => Recognition;

function recognitionClass(): RecognitionClass | undefined {
  const w = window as unknown as Record<string, RecognitionClass | undefined>;
  return w.SpeechRecognition ?? w.webkitSpeechRecognition;
}

export function useVoice(onHeard: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [interim, setInterim] = useState("");
  const [error, setError] = useState("");
  const [speaks, setSpeaks] = useState(false);
  const recognition = useRef<Recognition | null>(null);
  const heard = useRef(onHeard);
  heard.current = onHeard;

  useEffect(() => () => recognition.current?.stop(), []);

  function toggle() {
    if (listening) {
      recognition.current?.stop();
      return;
    }
    const Class = recognitionClass();
    if (!Class) return;
    window.speechSynthesis?.cancel();
    const r = new Class();
    r.lang = "en-IN"; // also transcribes Hinglish in Latin script
    r.interimResults = true;
    let final = "";
    r.onresult = (e) => {
      const results = Array.from(e.results);
      const text = results.map((result) => result[0]?.transcript ?? "").join(" ");
      setInterim(text);
      if (results.every((result) => result.isFinal)) final = text;
    };
    r.onerror = (e) => {
      if (e.error === "not-allowed") setError("Allow microphone access to order by voice.");
      else if (e.error !== "aborted") setError("I didn't catch that. Try again.");
    };
    r.onend = () => {
      setListening(false);
      setInterim("");
      if (final.trim()) {
        setSpeaks(true); // someone who speaks gets spoken answers
        heard.current(final.trim());
      }
    };
    recognition.current = r;
    setError("");
    setListening(true);
    r.start();
  }

  function speak(markdown: string) {
    if (!speaks || !window.speechSynthesis) return;
    const text = markdown.replace(/[*`#]/g, "").replace(/Order id:.*?\. /s, "").replace(/₹/g, "rupees ");
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "en-IN";
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utterance);
  }

  function setSpeaking(on: boolean) {
    setSpeaks(on);
    if (!on) window.speechSynthesis?.cancel();
  }

  return {
    supported: recognitionClass() !== undefined,
    listening,
    interim,
    error,
    speaks,
    setSpeaking,
    toggle,
    speak,
  };
}
