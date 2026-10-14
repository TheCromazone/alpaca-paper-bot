/**
 * Sound cues, synthesized with WebAudio — no audio files. Opt-in
 * (localStorage cromaz_sound = "on"); the AudioContext only exists after a
 * user gesture calls `unlockAudio()`, so a page load never makes noise and
 * browsers' autoplay policy is never tripped.
 *
 *   open / close — opening and closing bell (struck, inharmonic partials)
 *   fill         — an order went in (two bright blips)
 *   stop         — the 5-min synthetic stop sold something (falling pair)
 *   approval     — a proposal is waiting for you (rising arpeggio, twice)
 *   alert        — an alert / Loop / brief trigger fired (single ping)
 *   pause        — the kill switch engaged (low filtered glide)
 */
export type Cue = "open" | "close" | "fill" | "stop" | "approval" | "alert" | "pause";

let ctx: AudioContext | null = null;
let master: GainNode | null = null;

/** Create/resume the context. Call from a user gesture (click, key). */
export function unlockAudio(): boolean {
  if (typeof window === "undefined") return false;
  try {
    if (!ctx) {
      const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!AC) return false;
      ctx = new AC();
      master = ctx.createGain();
      master.gain.value = 0.55;
      master.connect(ctx.destination);
    }
    if (ctx.state === "suspended") void ctx.resume();
    return true;
  } catch {
    return false;
  }
}

type ToneOpts = { type?: OscillatorType; gain?: number; attack?: number; to?: number; lowpass?: number };

function tone(t0: number, freq: number, dur: number, { type = "sine", gain = 0.12, attack = 0.006, to, lowpass }: ToneOpts = {}) {
  if (!ctx || !master) return;
  const o = ctx.createOscillator();
  const g = ctx.createGain();
  o.type = type;
  o.frequency.setValueAtTime(freq, t0);
  if (to) o.frequency.exponentialRampToValueAtTime(to, t0 + dur);
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(gain, t0 + attack);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  let out: AudioNode = o;
  if (lowpass) {
    const f = ctx.createBiquadFilter();
    f.type = "lowpass";
    f.frequency.value = lowpass;
    o.connect(f);
    out = f;
  }
  out.connect(g).connect(master);
  o.start(t0);
  o.stop(t0 + dur + 0.05);
}

/** One bell strike: a struck-metal partial series with per-partial decay. */
function strike(t0: number, f: number, gain = 0.1, decay = 1.8) {
  const partials: [number, number, number][] = [
    [1, 1, 1],
    [2.0, 0.55, 0.7],
    [2.76, 0.4, 0.5],
    [4.07, 0.22, 0.35],
    [5.4, 0.12, 0.25],
  ];
  for (const [ratio, amp, d] of partials) tone(t0, f * ratio, decay * d, { gain: gain * amp, attack: 0.003 });
}

/** `fromGesture`: called inside a click right after `unlockAudio()`, when the
 *  context may still be resuming — schedule anyway. Background cues never
 *  queue up on a suspended context (they'd all play at once on resume). */
export function playCue(cue: Cue, fromGesture = false) {
  if (!ctx || ctx.state === "closed" || (ctx.state !== "running" && !fromGesture)) return;
  const t = ctx.currentTime + 0.02;
  switch (cue) {
    case "open":
      [0, 0.32, 0.64].forEach((d) => strike(t + d, 784, 0.09, 1.6));
      break;
    case "close":
      [0, 0.38, 0.76].forEach((d) => strike(t + d, 587, 0.1, 2.4));
      break;
    case "fill":
      tone(t, 1046.5, 0.07, { gain: 0.1 });
      tone(t + 0.075, 1568, 0.11, { gain: 0.09 });
      break;
    case "stop":
      tone(t, 740, 0.14, { type: "triangle", gain: 0.15 });
      tone(t + 0.15, 494, 0.24, { type: "triangle", gain: 0.15 });
      break;
    case "approval":
      [659.3, 830.6, 987.8].forEach((f, i) => tone(t + i * 0.085, f, 0.12, { type: "triangle", gain: 0.11 }));
      [659.3, 830.6, 987.8].forEach((f, i) => tone(t + 0.42 + i * 0.085, f, 0.12, { type: "triangle", gain: 0.06 }));
      break;
    case "alert":
      strike(t, 1318.5, 0.06, 0.7);
      break;
    case "pause":
      tone(t, 196, 0.34, { type: "sawtooth", gain: 0.13, to: 123, lowpass: 900 });
      break;
  }
}
