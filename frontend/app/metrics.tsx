"use client";

// Measured responsiveness for this session. Text timing is measured in the browser (send to
// first visible answer token); voice timing comes from the agent's session events.

export type Samples = {
  text: number[];
  voiceFirst: number[];
  voiceAck: number[];
  voiceAnswer: number[];
  interruption: number[];
  lookups: number[];
};

export const EMPTY_SAMPLES: Samples = {
  text: [],
  voiceFirst: [],
  voiceAck: [],
  voiceAnswer: [],
  interruption: [],
  lookups: [],
};

export function percentile(values: number[], p: number): number | null {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const rank = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[rank];
}

function Line({ label, values, target }: { label: string; values: number[]; target?: number }) {
  const p50 = percentile(values, 50);
  const p95 = percentile(values, 95);
  const ok = target !== undefined && p50 !== null ? p50 <= target : undefined;
  return (
    <tr>
      <td className="py-1 pr-2 text-slate-600">{label}</td>
      <td className="py-1 text-right font-mono">{values.length}</td>
      <td className={`py-1 text-right font-mono ${ok === false ? "text-amber-700" : ""}`}>
        {p50 !== null ? `${p50}` : "—"}
      </td>
      <td className="py-1 text-right font-mono">{p95 !== null ? `${p95}` : "—"}</td>
    </tr>
  );
}

export function Responsiveness({ samples }: { samples: Samples }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 text-xs shadow-sm">
      <div className="mb-1 font-semibold text-slate-900">Responsiveness (ms)</div>
      <table className="w-full">
        <thead className="text-slate-400">
          <tr>
            <th className="text-left font-normal">This session</th>
            <th className="text-right font-normal">n</th>
            <th className="text-right font-normal">p50</th>
            <th className="text-right font-normal">p95</th>
          </tr>
        </thead>
        <tbody>
          <Line label="Text: send → first token" values={samples.text} target={800} />
          <Line label="Voice: speech end → first audio" values={samples.voiceFirst} target={1200} />
          <Line label="Voice: acknowledgement" values={samples.voiceAck} />
          <Line label="Voice: answer after ack" values={samples.voiceAnswer} />
          <Line label="Interruption → playback stops" values={samples.interruption} target={250} />
          <Line label="Backend lookup (per call)" values={samples.lookups} />
        </tbody>
      </table>
    </div>
  );
}
