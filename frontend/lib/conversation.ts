// LiveKit room client for one FinServe conversation: text, voice and UI events.

import {
  ParticipantKind,
  Room,
  RoomEvent,
  Track,
  type RemoteParticipant,
  type RemoteTrack,
  type TextStreamReader,
} from "livekit-client";

export type ChatMessage = {
  id: string;
  role: "customer" | "assistant";
  text: string;
  final: boolean;
  channel: "text" | "voice";
};

export type CallRecord = {
  turn_id: string;
  router: string;
  action: string;
  operation: string | null;
  outcome: string;
  duration_ms: number;
  attempt: number;
};

export type Evidence = { source: string; id: string; version: number | null; as_of: string };

export type Proposal = {
  proposal_id: string;
  status: string;
  subject_type: "loan_payment" | "card_transaction";
  subject_id: string;
  product_label: string;
  amount: string;
  contested: "debit" | "bounce_charge" | "card_transaction";
  item_amount: string;
  occurred_on: string;
  description: string;
  reason: string;
  expires_at: string;
  resolution: string;
};

export type ServiceRequest = {
  request_id: string;
  request_type: string;
  status: string;
  product_id: string;
  subject_type: string;
  subject_id: string;
  amount: string;
  opened_on: string;
  created_at: string;
  updated_at: string;
  escalated_on?: string | null;
};

export type ResultKind =
  | "emi_change"
  | "prepayment"
  | "foreclosure"
  | "payments"
  | "loans"
  | "card_account"
  | "card_transactions"
  | "policy";

// Verified tool results rendered as cards; items keep the backend's field names.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type ResultItem = Record<string, any>;

export type ResultCard = {
  type: ResultKind;
  turn_id: string | null;
  items: ResultItem[];
  arguments: Record<string, unknown>;
  evidence: Evidence[];
};

export type MetricEvent = {
  metric: "slow_lookup" | "voice_first_audio" | "voice_ack" | "voice_answer" | "interruption_stop";
  value_ms: number;
  turn_id?: string | null;
  router?: string;
};

export type CardEvent =
  | { type: "dispute_proposal"; turn_id: string | null; proposal: Proposal }
  | { type: "service_request"; turn_id: string | null; request: ServiceRequest; created: boolean | null }
  | { type: "proposal_status"; turn_id: string | null; proposal_id: string; status: string }
  | ResultCard;

export type TurnTiming = { turnId: string; sentAt: number; firstTokenMs?: number };

type Handlers = {
  onMessage: (m: ChatMessage) => void;
  onCall: (c: CallRecord) => void;
  onTurn: (turnId: string, channel: string) => void;
  onFirstToken: (ms: number) => void;
  onAgentReady: (ready: boolean) => void;
  onAgentState: (state: AgentState) => void;
  onCard: (card: CardEvent) => void;
  onMetric: (metric: MetricEvent) => void;
};

/** LiveKit Agents publishes its state on the agent participant as `lk.agent.state`. */
export type AgentState = "initializing" | "idle" | "listening" | "thinking" | "speaking";
const AGENT_STATE_ATTR = "lk.agent.state";

const RPC_SET_MODE = "finserve.set_mode";

export class Conversation {
  readonly room = new Room({ adaptiveStream: true, dynacast: true });
  private agent?: RemoteParticipant;
  private audioEls: HTMLMediaElement[] = [];
  private pendingSentAt?: number;
  private voiceOn = false;
  private currentTurn?: string;
  private supersededTurns = new Set<string>();

  constructor(private h: Handlers) {}

  async connect(serverUrl: string, token: string) {
    const room = this.room;
    room.registerTextStreamHandler("lk.transcription", (reader, info) =>
      void this.readTranscription(reader, info.identity),
    );
    room.registerTextStreamHandler("finserve.calls", async (reader) => {
      this.h.onCall(JSON.parse(await reader.readAll()) as CallRecord);
    });
    room.registerTextStreamHandler("finserve.turn", async (reader) => {
      const ev = JSON.parse(await reader.readAll()) as { turn_id: string; channel: string };
      if (this.currentTurn) this.supersededTurns.add(this.currentTurn);
      this.currentTurn = ev.turn_id;
      this.h.onTurn(ev.turn_id, ev.channel);
    });
    room.registerTextStreamHandler("finserve.card", async (reader) => {
      const card = JSON.parse(await reader.readAll()) as CardEvent;
      // Results from a turn the customer has already replaced are discarded; status
      // updates for a proposal always apply.
      if (card.type !== "proposal_status" && card.turn_id && this.supersededTurns.has(card.turn_id)) return;
      this.h.onCard(card);
    });
    room.registerTextStreamHandler("finserve.metric", async (reader) => {
      this.h.onMetric(JSON.parse(await reader.readAll()) as MetricEvent);
    });
    room.on(RoomEvent.ParticipantConnected, (p) => this.trackAgent(p));
    room.on(RoomEvent.ParticipantDisconnected, (p) => {
      if (p === this.agent) {
        this.agent = undefined;
        this.h.onAgentReady(false);
        this.h.onAgentState("initializing");
      }
    });
    room.on(RoomEvent.ParticipantAttributesChanged, (_changed, p) => {
      if (p === this.agent) this.emitAgentState();
    });
    room.on(RoomEvent.TrackSubscribed, (track: RemoteTrack) => {
      if (track.kind === Track.Kind.Audio) {
        const el = track.attach();
        el.style.display = "none";
        document.body.appendChild(el);
        this.audioEls.push(el);
      }
    });
    await room.connect(serverUrl, token);
    room.remoteParticipants.forEach((p) => this.trackAgent(p));
  }

  private trackAgent(p: RemoteParticipant) {
    if (p.kind === ParticipantKind.AGENT) {
      this.agent = p;
      this.h.onAgentReady(true);
      this.emitAgentState();
    }
  }

  private emitAgentState() {
    const state = this.agent?.attributes[AGENT_STATE_ATTR] as AgentState | undefined;
    if (state) this.h.onAgentState(state);
  }

  private async readTranscription(reader: TextStreamReader, senderIdentity: string) {
    const attrs = reader.info.attributes ?? {};
    const segmentId = attrs["lk.segment_id"] ?? reader.info.id;
    const fromCustomer = senderIdentity === this.room.localParticipant.identity;
    // Agent replies carry the agent's audio track id even in text mode, so label them by the
    // mode in effect; the customer's lines are voice only when transcribed from the mic.
    const channel: ChatMessage["channel"] = fromCustomer
      ? attrs["lk.transcribed_track_id"] ? "voice" : "text"
      : this.voiceOn ? "voice" : "text";
    let text = "";
    for await (const chunk of reader) {
      if (!fromCustomer && text === "" && chunk && this.pendingSentAt !== undefined) {
        this.h.onFirstToken(Math.round(performance.now() - this.pendingSentAt));
        this.pendingSentAt = undefined;
      }
      text += chunk;
      this.h.onMessage({
        id: segmentId,
        role: fromCustomer ? "customer" : "assistant",
        text,
        final: false,
        channel,
      });
    }
    this.h.onMessage({
      id: segmentId,
      role: fromCustomer ? "customer" : "assistant",
      text,
      final: true,
      channel,
    });
  }

  get turnId(): string | undefined {
    return this.currentTurn;
  }

  async sendText(text: string): Promise<string> {
    const id = `local_${crypto.randomUUID()}`;
    this.pendingSentAt = performance.now();
    await this.room.localParticipant.sendText(text, { topic: "lk.chat" });
    return id;
  }

  /** Switch the same session between text and voice. Returns the mode actually in effect. */
  async setVoice(enabled: boolean): Promise<{ voice: boolean; error?: string }> {
    if (!enabled) {
      await this.room.localParticipant.setMicrophoneEnabled(false).catch(() => undefined);
      await this.sendMode(false).catch(() => undefined);
      this.voiceOn = false;
      return { voice: false };
    }
    if (!this.agent) return { voice: false, error: "Assistant is not connected yet." };

    const denied = await requestMicrophone();
    if (denied) return { voice: false, error: denied };

    // Unlocks playback of the assistant's audio; needs the click that started voice.
    await this.room.startAudio().catch(() => undefined);
    try {
      await this.room.localParticipant.setMicrophoneEnabled(true);
    } catch (e) {
      return { voice: false, error: `Could not start the microphone (${describe(e)}). Chat still works.` };
    }
    try {
      await this.sendMode(true);
    } catch (e) {
      await this.room.localParticipant.setMicrophoneEnabled(false).catch(() => undefined);
      return { voice: false, error: `The assistant did not switch to voice (${describe(e)}). Try again.` };
    }
    this.voiceOn = true;
    return { voice: true };
  }

  private async sendMode(voice: boolean) {
    if (!this.agent) return;
    await this.room.localParticipant.performRpc({
      destinationIdentity: this.agent.identity,
      method: RPC_SET_MODE,
      payload: JSON.stringify({ voice }),
    });
  }

  async disconnect() {
    this.audioEls.forEach((el) => el.remove());
    await this.room.disconnect();
  }
}

function describe(e: unknown): string {
  if (e instanceof Error) return e.name && e.name !== "Error" ? `${e.name}: ${e.message}` : e.message;
  return String(e);
}

/**
 * Ask the browser for the microphone, which shows its permission prompt the first time.
 * Returns null when access is granted, otherwise a message telling the customer what to change.
 */
async function requestMicrophone(): Promise<string | null> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
    return window.isSecureContext
      ? "This browser cannot use a microphone here. Open http://localhost:3000 in Chrome, Edge, Firefox or Safari."
      : "Microphone access needs a secure page. Open http://localhost:3000 (not an IP address), or use HTTPS.";
  }
  let stream: MediaStream | undefined;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    return null;
  } catch (e) {
    const name = e instanceof DOMException ? e.name : "";
    switch (name) {
      case "NotAllowedError":
      case "SecurityError":
        return (
          "Microphone access is blocked. Allow it from the icon at the left of the address bar " +
          "(site settings → Microphone → Allow), and check macOS System Settings → Privacy & Security → " +
          "Microphone for your browser. Then press Start voice again."
        );
      case "NotFoundError":
      case "OverconstrainedError":
        return "No microphone was found. Connect one and press Start voice again.";
      case "NotReadableError":
      case "AbortError":
        return "The microphone is in use by another app or could not start. Close that app and try again.";
      default:
        return `Could not open the microphone (${describe(e)}). Chat still works.`;
    }
  } finally {
    // LiveKit opens its own track; this one only obtained the permission.
    stream?.getTracks().forEach((t) => t.stop());
  }
}
