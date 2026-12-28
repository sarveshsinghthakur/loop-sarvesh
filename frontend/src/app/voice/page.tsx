"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Mic, Square, Volume2, RefreshCw, KeyRound, PhoneCall, Radio } from "lucide-react";
import { api, getToken } from "@/lib/api";
import { useApp } from "@/lib/store";

async function fetchAudio(name: string): Promise<string> {
  const token = await getToken();
  const res = await fetch(`/api/voice/audio/${encodeURIComponent(name)}`, { headers: { "X-LOOP-Token": token } });
  if (!res.ok) throw new Error("Audio could not be loaded");
  return URL.createObjectURL(await res.blob());
}

export default function VoicePage() {
  const app = useApp();
  const [cfg, setCfg] = useState<any>(null);
  const [voices, setVoices] = useState<any[]>([]);
  const [key, setKey] = useState("");
  const [text, setText] = useState("Hello, this is LOOP. I am ready to talk.");
  const [heard, setHeard] = useState("");
  const [reply, setReply] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [recording, setRecording] = useState(false);
  const [busy, setBusy] = useState(false);
  const [phone, setPhone] = useState("");
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const playback = useRef<HTMLAudioElement | null>(null);

  const interrupt = () => {
    if (playback.current) {
      playback.current.pause();
      playback.current = null;
    }
  };

  const load = useCallback(async () => {
    try {
      setCfg(await api<any>("/api/voice/config"));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { load(); }, [load]);

  const save = async (values: any) => {
    try {
      setCfg(await api<any>("/api/voice/config", { method: "PUT", json: values }));
      app.toast("Voice settings saved", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const saveKey = async () => {
    if (!key.trim()) return app.toast("Enter an API key", "error");
    try {
      await api("/api/voice/key", { method: "POST", json: { api_key: key.trim() } });
      setKey("");
      await load();
      app.toast("ElevenLabs key saved to the encrypted vault", "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const loadVoices = async () => {
    try {
      setVoices(await api<any[]>("/api/voice/voices"));
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  const play = async (url: string) => {
    interrupt();
    const audio = new Audio(url);
    playback.current = audio;
    audio.onended = () => URL.revokeObjectURL(url);
    await audio.play();
  };

  const speak = async () => {
    setBusy(true);
    try {
      const token = await getToken();
      const res = await fetch("/api/voice/tts", {
        method: "POST",
        headers: { "X-LOOP-Token": token, "Content-Type": "application/json" },
        body: JSON.stringify({ text, save: false }),
      });
      if (!res.ok) throw new Error((await res.json()).detail ?? "Speech failed");
      const url = URL.createObjectURL(await res.blob());
      await play(url);
    } catch (e: any) {
      app.toast(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const start = async () => {
    if (!cfg?.enabled) return app.toast("Turn voice mode on first", "error");
    interrupt();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const media = new MediaRecorder(stream);
      chunks.current = [];
      media.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
      media.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunks.current, { type: media.mimeType || "audio/webm" });
        setBusy(true);
        try {
          const token = await getToken();
          const form = new FormData();
          form.append("file", blob, "speech.webm");
          if (conversationId) form.append("conversation_id", conversationId);
          form.append("agent", "voice");
          const res = await fetch("/api/voice/turn", { method: "POST", headers: { "X-LOOP-Token": token }, body: form });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail ?? "Voice turn failed");
          setHeard(data.heard || "");
          setReply(data.reply || data.error || "");
          if (data.conversation_id) setConversationId(data.conversation_id);
          if (data.audio_file) {
            await play(await fetchAudio(data.audio_file));
          }
        } catch (e: any) {
          app.toast(e.message, "error");
        } finally {
          setBusy(false);
        }
      };
      media.start();
      recorder.current = media;
      setRecording(true);
    } catch (e: any) {
      app.toast(`Microphone unavailable: ${e.message}`, "error");
    }
  };

  const stop = () => {
    recorder.current?.stop();
    recorder.current = null;
    setRecording(false);
  };

  const call = async () => {
    if (!confirm(`Start an ElevenLabs phone call to ${phone}? This costs credits and needs explicit authorization.`)) return;
    try {
      const result = await api<any>("/api/voice/call", { method: "POST", json: { to_number: phone, authorized: true } });
      app.toast(`Call started: ${JSON.stringify(result.call).slice(0, 120)}`, "ok");
    } catch (e: any) {
      app.toast(e.message, "error");
    }
  };

  return (
    <>
      <div className="topbar">
        <div>
          <div className="topbar-title">Talk to LOOP</div>
          <div className="topbar-sub">Speak naturally · ElevenLabs speech-to-text and speech-to-speech · same model and tools as chat</div>
        </div>
        <button className="btn" onClick={load}><RefreshCw size={13} /> Refresh</button>
      </div>

      <div className="workspace">
        <div className="workspace-pad">
          {!cfg ? (
            <div className="row gap-8 muted small"><span className="spinner" /> Loading…</div>
          ) : (
            <div className="grid grid-2" style={{ alignItems: "start" }}>
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 10 }}>
                    <Radio size={16} /> <span className="strong small">Live conversation</span>
                    <span className={`badge tiny ${cfg.enabled ? "badge-ok" : ""}`} style={{ marginLeft: "auto" }}>{cfg.enabled ? "on" : "off"}</span>
                  </div>
                  <p className="tiny muted">
                    Hold the button, speak, release. LOOP transcribes with ElevenLabs, answers with the voice agent, and speaks the reply.
                  </p>
                  <div className="row gap-8 mt-12">
                    {recording ? (
                      <button className="btn btn-primary" onClick={stop}><Square size={13} /> Stop &amp; send</button>
                    ) : (
                      <button className="btn btn-primary" onClick={start} disabled={busy}>
                        {busy ? <span className="spinner" /> : <Mic size={13} />} Hold to talk
                      </button>
                    )}
                    <button className="btn" onClick={speak} disabled={busy}><Volume2 size={13} /> Test speech</button>
                  </div>
                  {(heard || reply) && (
                    <div className="mt-16">
                      {heard && <div className="small"><b>You said:</b> {heard}</div>}
                      {reply && <div className="small mt-8"><b>LOOP:</b> {reply}</div>}
                    </div>
                  )}
                  <div className="tiny faint mt-8">Conversation: <span className="mono">{conversationId ? conversationId.slice(0, 8) : "new"}</span></div>
                </div>

                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 8 }}>
                    <KeyRound size={15} />
                    <span className="strong small">{cfg.provider === "gemini" ? "Gemini" : "ElevenLabs"} API key</span>
                  </div>
                  <div className="row gap-4">
                    <input
                      className="input"
                      type="password"
                      value={key}
                      onChange={(e) => setKey(e.target.value)}
                      placeholder={cfg.has_key ? "key stored — enter a new one to replace" : cfg.provider === "gemini" ? "AIza…" : "xi-api-key"}
                    />
                    <button className="btn" onClick={saveKey}>Save</button>
                  </div>
                  <div className="tiny faint mt-8">One key is stored per provider, encrypted in the local vault.</div>
                </div>

                <div className="card">
                  <div className="row gap-8" style={{ marginBottom: 8 }}><PhoneCall size={15} /> <span className="strong small">Voice call (optional)</span></div>
                  <input className="input" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+91…" />
                  <div className="row gap-8 mt-8">
                    <button className="btn" onClick={call} disabled={!cfg.agent_id}>Call with ElevenLabs agent</button>
                  </div>
                  <div className="tiny faint mt-8">
                    Calls use ElevenLabs (not Gemini). Needs an ElevenLabs key, an agent ID and a Twilio phone number ID below. Calls need explicit authorization every time.
                  </div>
                </div>
              </div>

              <div className="card">
                <div className="strong small" style={{ marginBottom: 10 }}>Voice configuration</div>
                <div className="field">
                  <label className="field-label">Speech provider</label>
                  <select className="select" value={cfg.provider} onChange={(e) => save({ provider: e.target.value })}>
                    <option value="gemini">Google Gemini (same API key as chat)</option>
                    <option value="elevenlabs">ElevenLabs</option>
                  </select>
                  <div className="tiny faint mt-4">Switching provider loads that provider's default TTS/STT model and voice.</div>
                </div>
                <div className="field">
                  <label className="field-label">Voice mode</label>
                  <button className={`btn ${cfg.enabled ? "" : "btn-primary"}`} onClick={() => save({ enabled: !cfg.enabled })}>
                    {cfg.enabled ? "Turn off" : "Turn on"}
                  </button>
                </div>
                <div className="field">
                  <label className="field-label">Voice</label>
                  <div className="row gap-4">
                    <select className="select" value={cfg.voice_id} onChange={(e) => save({ voice_id: e.target.value, voice_name: voices.find((v) => v.voice_id === e.target.value)?.name || "" })}>
                      <option value={cfg.voice_id}>{cfg.voice_name || cfg.voice_id}</option>
                      {voices.filter((v) => v.voice_id !== cfg.voice_id).map((v) => (
                        <option key={v.voice_id} value={v.voice_id}>{v.name}</option>
                      ))}
                    </select>
                    <button className="btn" onClick={loadVoices}>Load voices</button>
                  </div>
                </div>
                <div className="grid grid-2">
                  <div className="field">
                    <label className="field-label">TTS model</label>
                    <input className="input mono" value={cfg.model_id} onChange={(e) => setCfg({ ...cfg, model_id: e.target.value })} onBlur={() => save({ model_id: cfg.model_id })} />
                  </div>
                  <div className="field">
                    <label className="field-label">STT model</label>
                    <input className="input mono" value={cfg.stt_model} onChange={(e) => setCfg({ ...cfg, stt_model: e.target.value })} onBlur={() => save({ stt_model: cfg.stt_model })} />
                  </div>
                </div>
                {[
                  ["stability", 0, 1],
                  ["similarity_boost", 0, 1],
                  ["style", 0, 1],
                ].map(([k, min, max]) => (
                  <div className="field" key={String(k)}>
                    <label className="field-label">{String(k)} · {Number(cfg[String(k)]).toFixed(2)}</label>
                    <input
                      type="range" min={min as number} max={max as number} step={0.05}
                      value={cfg[String(k)]}
                      onChange={(e) => setCfg({ ...cfg, [String(k)]: Number(e.target.value) })}
                      onMouseUp={() => save({ [String(k)]: cfg[String(k)] })}
                    />
                  </div>
                ))}
                <div className="field">
                  <label className="field-label">Test text</label>
                  <textarea className="textarea" rows={2} value={text} onChange={(e) => setText(e.target.value)} />
                </div>
                <div className="field">
                  <label className="field-label">ElevenLabs agent ID (calls)</label>
                  <input className="input mono" value={cfg.agent_id ?? ""} onChange={(e) => setCfg({ ...cfg, agent_id: e.target.value })} onBlur={() => save({ agent_id: cfg.agent_id })} />
                </div>
                <div className="field">
                  <label className="field-label">Twilio phone number ID</label>
                  <input className="input mono" value={cfg.phone_number_id ?? ""} onChange={(e) => setCfg({ ...cfg, phone_number_id: e.target.value })} onBlur={() => save({ phone_number_id: cfg.phone_number_id })} />
                </div>
                <div className="tiny faint">
                  Microphone access is requested by the browser only when you press Hold to talk.
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </>
  );
}
