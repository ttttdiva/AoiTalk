export type ResumeCursor = { epoch: string; seq: number };

/** Tracks delivered and applied positions separately: reconnect must use applied. */
export class WebSocketResumeTracker {
  private cursor: ResumeCursor | null = null;
  private delivered = 0;
  private resyncPending = false;

  getResume(): ResumeCursor | undefined {
    return this.cursor ? { ...this.cursor } : undefined;
  }

  /** Discard unacknowledged deliveries before replaying them on a new socket. */
  disconnect(): void {
    this.delivered = this.cursor?.seq ?? 0;
  }

  // `replayed` counts are not compared: the server may withhold events per
  // connection, and replayed events are de-duplicated by sequence number.
  resume(epoch: string, head: number, status: string): "ready" | "replaying" | "reset" {
    if (status === "fresh" || status === "reset" || !this.cursor || this.cursor.epoch !== epoch) {
      this.cursor = { epoch, seq: head };
      this.delivered = head;
      const reset = status !== "fresh" || this.resyncPending;
      this.resyncPending = reset;
      return reset ? "reset" : "ready";
    }
    return "ready";
  }

  receive(epoch: string, seq: number): "accept" | "duplicate" | "gap" | "epoch" {
    if (!this.cursor || epoch !== this.cursor.epoch) {
      this.cursor = { epoch, seq: 0 };
      this.delivered = seq;
      return "epoch";
    }
    if (seq <= this.delivered) return "duplicate";
    if (seq !== this.delivered + 1) { this.delivered = seq; return "gap"; }
    this.delivered = seq;
    return seq <= this.cursor.seq ? "duplicate" : "accept";
  }

  isReplaying(): boolean { return false; }
  isResyncPending(): boolean { return this.resyncPending; }

  completeResync(): void { this.resyncPending = false; }

  acknowledge(epoch: string, seq: number): void {
    if (!this.cursor || this.cursor.epoch !== epoch || seq <= this.cursor.seq) return;
    this.cursor.seq = seq;
  }
}
