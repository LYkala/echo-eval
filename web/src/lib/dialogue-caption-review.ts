import { safeTimingFields } from "./dialogue-original";

type Event = Record<string, unknown>;
type Capture = {
  question_event_index?: number; question_playback_completed?: boolean;
  wake_event?: Event; match_status?: string;
};

export type CaptionReview = {
  kind: "final" | "draft"; text: string; multiple: boolean; stopRequested: boolean;
  interrupted?: boolean; others?: {text:string; interrupted:boolean}[];
};

const scope = ["run", "request_id", "generation", "session_id"];
const sameScope = (a: Event, b: Event) => scope.every(k => a[k] === b[k]);
const validId = (x: unknown) => typeof x === "string" && x.trim() !== "" || Number.isSafeInteger(x);
const sequence = (e: Event) => Number.isSafeInteger(e.record_seq) ? e.record_seq as number : -1;
const invalid = (e: Event) => e.gap || e.suppressed || e.interrupted || e.afterAudioClosed;

// Mirror the Agent's multipart checks. The compact INFO record carries a UTF-16
// length, not another part. Its position in the appended log is immaterial.
function assemble(version: Event[], complete: boolean, interrupted: boolean) {
  const parts = new Map<number, string>();
  let count: number | undefined;
  const lengths = new Set<unknown>();
  for (const e of version) {
    if (e.complete !== complete || Boolean(e.interrupted) !== interrupted ||
        e.gap || e.suppressed || e.afterAudioClosed || !safeTimingFields(e)) return;
    if (e.text == null && Number.isSafeInteger(e.text_length)) {
      lengths.add(e.text_length);
      continue;
    }
    const n = e.parts ?? 1, i = e.part ?? 1;
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n < 1 || n > version.length ||
        (count !== undefined && count !== n) || typeof i !== "number" || !Number.isSafeInteger(i) ||
        i < 1 || i > n || typeof e.text !== "string" || (parts.has(i) && parts.get(i) !== e.text)) return;
    count = n;
    parts.set(i, e.text);
  }
  if (!count || parts.size !== count) return;
  const text = Array.from({length: count}, (_, i) => parts.get(i + 1)).join("");
  if (lengths.size && (lengths.size !== 1 || !lengths.has(text.length))) return;
  return text.trim() || undefined;
}

// For review only. Never populate the attributed reply, scoring CSV or QA history.
export function reviewCaption(timeline: Event[], appended: Event[], meta: Capture,
                              owners: Map<string, number>, turn: number): CaptionReview | undefined {
  const start = meta.question_event_index;
  if (start === undefined || !Number.isSafeInteger(start) || start < 0 || start >= timeline.length ||
      meta.question_playback_completed === false) return;
  const window = timeline.slice(start);
  const wake = meta.wake_event ?? {};
  const current = (e: Event) => scope.every(k => wake[k] == null || e[k] === wake[k]);
  const signals = window.filter(e => current(e) && ["ASR_FINAL", "TTS_FIRST_OUTPUT", "TTS_TEXT"].includes(String(e.event)));
  // Raw log lines may arrive late or belong to the pre-question portion of this session.
  const first = signals.find(e => sequence(e) >= 0);
  const anchors = signals.filter(e => e.event !== "TTS_TEXT" && e.session_id != null);
  const rows = signals.filter(e => e.event === "TTS_TEXT");
  if (first) {
    for (const e of appended) {
      if (e.event === "TTS_TEXT" && current(e) && sequence(e) >= sequence(first) &&
          signals.some(s => sameScope(s, e) && s.utterance === e.utterance)) rows.push(e);
    }
  }
  if (!rows.length) return;
  const streams = new Map<string, Event[]>();
  for (const e of rows) {
    const key = JSON.stringify([...scope.map(k => e[k]), e.utterance, e.turn]);
    if (!streams.has(key)) streams.set(key, []);
    streams.get(key)!.push(e);
  }
  const candidates: {caption:CaptionReview; seq:number}[] = [];
  for (const stream of streams.values()) {
    const last = stream.reduce((a, b) => sequence(a) > sequence(b) ? a : b);
    const owner = owners.get([last.run, last.request_id, last.session_id, last.utterance].join("/"));
    if (owner !== undefined && owner !== turn) continue;
    if (anchors.length && !anchors.some(a => sameScope(a, last))) continue;
    if (last.complete !== true && last.complete !== false) continue;
    const version = stream.filter(e => e.revision === last.revision && e.text_id === last.text_id);
    const interrupted = last.interrupted === true;
    if (interrupted && !last.complete) continue;
    const text = assemble(version, last.complete, interrupted);
    if (!text) continue;
    const stop = window.find(e => e.event === "INTERRUPT_REQUESTED" && sameScope(e, last));
    const stopRequested = !!stop && sequence(stop) > sequence(last) && sequence(last) >= 0;
    if (!last.complete) {
      // A draft needs a unique speaker stream and the question's own ASR/playback pair.
      // A second unlabelled playback is not evidence that the draft was spoken in full.
      if (streams.size !== 1 || !meta.question_playback_completed || meta.match_status !== "matched" ||
          !stopRequested || ![...scope, "turn", "utterance", "revision", "text_id"].every(k => validId(last[k]))) continue;
      const output = signals.find(e => e.event === "TTS_FIRST_OUTPUT");
      if (!output || invalid(output) || !sameScope(output, last) || output.utterance !== last.utterance ||
          !output.request_turn || sequence(output) >= sequence(last) ||
          !signals.some(e => e.event === "ASR_FINAL" && e.complete === true && !invalid(e) &&
            sameScope(e, last) && e.turn === output.request_turn && e.utterance === last.utterance &&
            sequence(e) >= 0 && sequence(e) < sequence(output)) ||
          signals.some(e => (e.request_turn && e.request_turn !== output.request_turn) ||
            (e.event === "ASR_FINAL" && e.turn !== output.request_turn))) continue;
    }
    const caption: CaptionReview = {kind: last.complete ? "final" : "draft", text, multiple: streams.size > 1, stopRequested};
    if (interrupted) caption.interrupted = true;
    candidates.push({caption, seq:sequence(last)});
  }
  // Preserve distinct finals for inspection, without concatenating different replies.
  const distinct = new Map<string, CaptionReview>();
  for (const {caption} of candidates.sort((a,b) => b.seq - a.seq)) {
    const prev = distinct.get(caption.text);
    if (!prev) distinct.set(caption.text, caption);
    else if (caption.interrupted) prev.interrupted = true;
  }
  const [primary, ...others] = distinct.values();
  if (others.length) primary.others = others.map(c => ({text:c.text, interrupted:!!c.interrupted}));
  return primary;
}
