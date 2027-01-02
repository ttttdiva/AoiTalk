// Gallery-local, bounded memory cache. Never use persistent storage or bypass
// the authenticated endpoint: the server intentionally sends private, no-store.
type Kind = "thumb" | "preview";
type Entry = {
  url: string;
  kind: Kind;
  refs: number;
  priority: number;
  touched: number;
  controller: AbortController;
  state: "queued" | "loading" | "ready";
  promise: Promise<string>;
  resolve: (src: string) => void;
  reject: (reason: unknown) => void;
  src?: string;
  bytes: number;
  decoded?: HTMLImageElement;
};

export class PhotoImageCache {
  private entries = new Map<string, Entry>();
  private active = { thumb: 0, preview: 0 };
  private clock = 0;

  get supported() {
    return typeof URL.createObjectURL === "function" && typeof URL.revokeObjectURL === "function";
  }

  peek(url: string) {
    return this.entries.get(url)?.src;
  }

  acquire(url: string, kind: Kind, priority = 0) {
    if (!this.supported) return { promise: Promise.resolve(url), release: () => {} };
    let entry = this.entries.get(url);
    if (!entry) {
      let resolve!: Entry["resolve"];
      let reject!: Entry["reject"];
      const promise = new Promise<string>((ok, fail) => { resolve = ok; reject = fail; });
      // Speculative requests may be released before an observer attaches.
      void promise.catch(() => {});
      entry = { url, kind, refs: 0, priority, touched: ++this.clock,
        controller: new AbortController(), state: "queued", promise, resolve, reject, bytes: 0 };
      this.entries.set(url, entry);
    }
    const current = entry;
    current.refs++;
    current.priority = Math.max(current.priority, priority);
    current.touched = ++this.clock;
    this.pump();
    let released = false;
    return {
      promise: current.promise,
      release: () => {
        if (released) return;
        released = true;
        current.refs--;
        // A newly selected image can retain its old speculative request in the
        // same React commit without an abort/restart between effect cleanups.
        queueMicrotask(() => {
          if (current.refs === 0 && current.state !== "ready" && this.entries.get(url) === current) this.remove(current);
          this.trim();
          this.pump();
        });
      },
    };
  }

  private remove(entry: Entry) {
    if (this.entries.get(entry.url) !== entry) return;
    this.entries.delete(entry.url);
    entry.controller.abort();
    if (entry.state === "queued") entry.reject(new DOMException("Aborted", "AbortError"));
    if (entry.src) URL.revokeObjectURL(entry.src);
    entry.decoded = undefined;
  }

  private trim() {
    for (const kind of ["thumb", "preview"] as const) {
      const ready = Array.from(this.entries.values()).filter((entry) => entry.kind === kind && entry.state === "ready");
      let bytes = ready.reduce((sum, entry) => sum + entry.bytes, 0);
      let count = ready.length;
      const maxCount = kind === "thumb" ? 180 : 8;
      const maxBytes = (kind === "thumb" ? 24 : 40) * 1024 * 1024;
      for (const entry of ready.sort((a, b) => a.touched - b.touched)) {
        if (count <= maxCount && bytes <= maxBytes) break;
        if (entry.refs) continue;
        count--;
        bytes -= entry.bytes;
        this.remove(entry);
      }
    }
  }

  private pump() {
    const queued = Array.from(this.entries.values()).filter((entry) => entry.state === "queued" && entry.refs > 0)
      .sort((a, b) => b.priority - a.priority || a.touched - b.touched);
    for (const entry of queued) {
      // Two neighboring previews can load in parallel; reserve an additional
      // slot for the actively opened image, ahead of speculative work.
      const limit = entry.kind === "thumb" ? 6 : entry.priority >= 2 ? 3 : 2;
      if (this.active[entry.kind] >= limit) continue;
      entry.state = "loading";
      this.active[entry.kind]++;
      void this.load(entry);
    }
  }

  private async load(entry: Entry) {
    try {
      const response = await fetch(entry.url, {
        credentials: "include", cache: "no-store", signal: entry.controller.signal,
        priority: entry.priority >= 2 ? "high" : entry.kind === "preview" ? "low" : "auto",
      });
      if (!response.ok) throw new Error("画像を読み込めませんでした");
      const blob = await response.blob();
      if (entry.controller.signal.aborted || this.entries.get(entry.url) !== entry) throw new DOMException("Aborted", "AbortError");
      if (!blob.type.startsWith("image/")) throw new Error("画像形式が不正です");
      const src = URL.createObjectURL(blob);
      entry.src = src;
      entry.bytes = blob.size;
      // Decode the upcoming preview before it is selected, not after the next
      // key press. Bound retained decoded images separately from thumbnails.
      if (entry.kind === "preview") {
        const image = new Image();
        image.src = src;
        entry.decoded = image;
        // Resolve the URL immediately; the renderer can display progressively
        // while speculative decoding runs without blocking the request slot.
        void image.decode?.().catch(() => {});
      }
      entry.state = "ready";
      entry.resolve(src);
      this.trim();
    } catch (error) {
      this.remove(entry);
      entry.reject(error);
    } finally {
      this.active[entry.kind]--;
      this.pump();
    }
  }

  invalidate(url: string) {
    const entry = this.entries.get(url);
    if (entry) this.remove(entry);
  }

  clear() {
    for (const entry of this.entries.values()) this.remove(entry);
  }
}
