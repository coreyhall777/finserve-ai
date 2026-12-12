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

export type TurnTiming = { turnId: string; sentAt: number; firstTokenMs?: number };

type Handlers = {
  onMessage: (m: ChatMessage) => void;
  onCall: (c: CallRecord) => void;
  onTurn: (turnId: string, channel: string) => void;
  onFirstToken: (ms: number) => void;
  onAgentReady: (ready: boolean) => void;
};

const RPC_SET_MODE = "finserve.set_mode";

export class Conversation {
  readonly room = new Room({ adaptiveStream: true, dynacast: true });
  private agent?: RemoteParticipant;
  private audioEls: HTMLMediaElement[] = [];
  private pendingSentAt?: number;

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
      this.h.onTurn(ev.turn_id, ev.channel);
    });
    room.on(RoomEvent.ParticipantConnected, (p) => this.trackAgent(p));
    room.on(RoomEvent.ParticipantDisconnected, (p) => {
      if (p === this.agent) {
        this.agent = undefined;
        this.h.onAgentReady(false);
      }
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
    }
  }

  private async readTranscription(reader: TextStreamReader, senderIdentity: string) {
    const attrs = reader.info.attributes ?? {};
    const segmentId = attrs["lk.segment_id"] ?? reader.info.id;
    const fromCustomer = senderIdentity === this.room.localParticipant.identity;
    const isVoiceTranscript = Boolean(attrs["lk.transcribed_track_id"]);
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
        channel: isVoiceTranscript ? "voice" : "text",
      });
    }
    this.h.onMessage({
      id: segmentId,
      role: fromCustomer ? "customer" : "assistant",
      text,
      final: true,
      channel: isVoiceTranscript ? "voice" : "text",
    });
  }

  async sendText(text: string): Promise<string> {
    const id = `local_${crypto.randomUUID()}`;
    this.pendingSentAt = performance.now();
    await this.room.localParticipant.sendText(text, { topic: "lk.chat" });
    return id;
  }

  /** Switch the same session between text and voice. Returns the mode actually in effect. */
  async setVoice(enabled: boolean): Promise<{ voice: boolean; error?: string }> {
    if (enabled) {
      try {
        await this.room.startAudio();
        await this.room.localParticipant.setMicrophoneEnabled(true);
      } catch {
        return { voice: false, error: "Microphone permission was denied. Chat still works." };
      }
    } else {
      await this.room.localParticipant.setMicrophoneEnabled(false);
    }
    if (!this.agent) return { voice: false, error: "Assistant is not connected yet." };
    await this.room.localParticipant.performRpc({
      destinationIdentity: this.agent.identity,
      method: RPC_SET_MODE,
      payload: JSON.stringify({ voice: enabled }),
    });
    return { voice: enabled };
  }

  async disconnect() {
    this.audioEls.forEach((el) => el.remove());
    await this.room.disconnect();
  }
}
