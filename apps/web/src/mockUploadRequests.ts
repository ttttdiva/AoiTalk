import { vi } from 'vitest';

export function mockUploadRequests() {
  // Uploads report real byte progress over XHR; delegate to the fetch mock.
  vi.stubGlobal('XMLHttpRequest', class {
    upload: { onprogress?: (event: ProgressEvent) => void } = {};
    onload?: () => void; onerror?: () => void; onabort?: () => void;
    status = 0; statusText = ''; responseText = ''; responseURL = '';
    withCredentials = false;
    private method = 'GET'; private url = '';
    private headers = new Headers();
    private controller = new AbortController();
    private aborted = false;
    open(method: string, url: string) { this.method = method; this.url = url; }
    setRequestHeader(key: string, value: string) { this.headers.set(key, value); }
    abort() { this.aborted = true; this.controller.abort(); this.onabort?.(); }
    send(body?: BodyInit | null) {
      const total = typeof body === 'string' ? body.length : body instanceof Blob ? body.size : 100;
      this.upload.onprogress?.({ lengthComputable: true, loaded: total, total } as ProgressEvent);
      fetch(this.url, { method: this.method, headers: this.headers, body: body ?? null,
        signal: this.controller.signal }).then(async response => {
        if (this.aborted) return;
        this.status = response.status;
        this.responseText = await response.text();
        this.onload?.();
      }, () => { if (!this.aborted) this.onerror?.(); });
    }
  });
}
