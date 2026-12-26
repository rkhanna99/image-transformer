export interface PreviewQueueTimers {
  setTimeout(callback: () => void, delayMs: number): unknown;
  clearTimeout(handle: unknown): void;
}

export interface PreviewQueueTask<T> {
  identity: string;
  key: string;
  delayMs: number;
  run: (signal: AbortSignal) => Promise<T>;
  isCurrent?: () => boolean;
  onSuccess?: (value: T) => void;
  onError?: (error: unknown) => void;
}

export interface PreviewQueueOptions {
  busy?: { current: boolean };
  timeoutMs?: number;
  timers?: PreviewQueueTimers;
  onSettled?: () => void;
}

type StoredTask = PreviewQueueTask<unknown> & { cancelled: boolean; retryCount: number };
type ActiveTask = { task: StoredTask; controller: AbortController };

const defaultTimers: PreviewQueueTimers = {
  setTimeout: (callback, delayMs) => setTimeout(callback, delayMs),
  clearTimeout: handle => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

function namedError(message: string, name: string): Error {
  const error = new Error(message);
  error.name = name;
  return error;
}

function statusOf(error: unknown): number | undefined {
  if (!error || typeof error !== "object" || !("status" in error)) return undefined;
  const status = error.status;
  return typeof status === "number" ? status : undefined;
}

/**
 * One latest-only admission lane for remote workspace previews.
 *
 * The busy reference is shared with the pre-migration feature controllers so
 * their existing timer wakeups and queue work participate in one gate.
 */
export class PreviewQueue {
  private readonly busy: { current: boolean };
  private readonly timeoutMs: number;
  private readonly timers: PreviewQueueTimers;
  private readonly onSettled?: () => void;
  private pending: StoredTask | null = null;
  private pendingTimer: unknown | null = null;
  private pendingReady = false;
  private active: ActiveTask | null = null;
  private latest: StoredTask | null = null;
  private disposed = false;

  constructor(options: PreviewQueueOptions = {}) {
    this.busy = options.busy ?? { current: false };
    this.timeoutMs = Math.max(1, options.timeoutMs ?? 30_000);
    this.timers = options.timers ?? defaultTimers;
    this.onSettled = options.onSettled;
  }

  get isBusy(): boolean {
    return this.busy.current;
  }

  /** Re-enable a queue after React StrictMode replays an effect cleanup. */
  activate(): void {
    this.disposed = false;
  }

  schedule<T>(task: PreviewQueueTask<T>): void {
    if (this.disposed) return;

    this.cancelPending();
    if (this.active) {
      this.active.task.cancelled = true;
      this.active.controller.abort(namedError("Preview was superseded.", "AbortError"));
    }

    const stored: StoredTask = {
      ...task,
      delayMs: Number.isFinite(task.delayMs) ? Math.max(0, task.delayMs) : 0,
      cancelled: false,
      retryCount: 0,
    } as StoredTask;
    this.pending = stored;
    this.latest = stored;
    this.pendingReady = false;
    this.armPending(stored, stored.delayMs);
  }

  /** Drop queued or active work matching identity, or all work when omitted. */
  invalidate(identity?: string): void {
    if (this.disposed) return;
    if (this.pending && (identity === undefined || this.pending.identity === identity)) {
      const pending = this.pending;
      pending.cancelled = true;
      this.cancelPending();
      if (this.latest === pending) this.latest = null;
    }
    if (this.active && (identity === undefined || this.active.task.identity === identity)) {
      const active = this.active;
      active.task.cancelled = true;
      if (this.latest === active.task) this.latest = null;
      active.controller.abort(namedError("Preview identity was invalidated.", "AbortError"));
    }
  }

  /** Keep only work for the currently rendered workspace identity. */
  invalidateExcept(identity: string): void {
    if (this.disposed) return;
    if (this.pending && this.pending.identity !== identity) {
      const pending = this.pending;
      pending.cancelled = true;
      this.cancelPending();
      if (this.latest === pending) this.latest = null;
    }
    if (this.active && this.active.task.identity !== identity) {
      const active = this.active;
      active.task.cancelled = true;
      if (this.latest === active.task) this.latest = null;
      active.controller.abort(namedError("Preview identity was invalidated.", "AbortError"));
    }
  }

  /** Called when a legacy controller releases the shared admission reference. */
  wake(): void {
    this.pump();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.cancelPending();
    if (this.active) {
      const active = this.active;
      active.task.cancelled = true;
      active.controller.abort(namedError("Preview scheduler was disposed.", "AbortError"));
    }
    this.latest = null;
  }

  private armPending(task: StoredTask, delayMs: number): void {
    this.cancelPendingTimer();
    this.pendingTimer = this.timers.setTimeout(() => {
      this.pendingTimer = null;
      if (this.pending !== task || task.cancelled || this.disposed) return;
      this.pendingReady = true;
      this.pump();
    }, delayMs);
  }

  private cancelPendingTimer(): void {
    if (this.pendingTimer === null) return;
    this.timers.clearTimeout(this.pendingTimer);
    this.pendingTimer = null;
  }

  private cancelPending(): void {
    this.cancelPendingTimer();
    if (this.pending) this.pending.cancelled = true;
    this.pending = null;
    this.pendingReady = false;
  }

  private isCurrent(task: StoredTask): boolean {
    if (this.disposed || task.cancelled || this.latest !== task) return false;
    try {
      return task.isCurrent?.() !== false;
    } catch {
      return false;
    }
  }

  private pump(): void {
    if (this.disposed || this.active || !this.pending || !this.pendingReady || this.busy.current) return;

    const task = this.pending;
    this.pending = null;
    this.pendingReady = false;
    if (!this.isCurrent(task)) {
      task.cancelled = true;
      if (this.latest === task) this.latest = null;
      return;
    }

    const active: ActiveTask = { task, controller: new AbortController() };
    this.active = active;
    this.busy.current = true;
    void this.execute(active);
  }

  private async execute(active: ActiveTask): Promise<void> {
    let timeoutTimer: unknown | null = null;
    let rejectOnAbort: (() => void) | null = null;
    const abortPromise = new Promise<never>((_resolve, reject) => {
      rejectOnAbort = () => reject(active.controller.signal.reason ?? namedError("Preview was aborted.", "AbortError"));
      active.controller.signal.addEventListener("abort", rejectOnAbort, { once: true });
      if (active.controller.signal.aborted) rejectOnAbort();
    });

    let succeeded = false;
    let result: unknown;
    let failure: unknown;
    try {
      timeoutTimer = this.timers.setTimeout(() => {
        active.controller.abort(namedError("Preview request timed out.", "TimeoutError"));
      }, this.timeoutMs);
      result = await Promise.race([
        Promise.resolve().then(() => {
          if (active.controller.signal.aborted || !this.isCurrent(active.task)) {
            throw active.controller.signal.reason ?? namedError("Preview identity was invalidated.", "AbortError");
          }
          return active.task.run(active.controller.signal);
        }),
        abortPromise,
      ]);
      succeeded = true;
    } catch (error) {
      failure = error;
    } finally {
      if (timeoutTimer !== null) this.timers.clearTimeout(timeoutTimer);
      if (rejectOnAbort) active.controller.signal.removeEventListener("abort", rejectOnAbort);
      if (this.active === active) {
        this.active = null;
        this.busy.current = false;
      }
    }

    let retryScheduled = false;
    try {
      if (succeeded) {
        if (this.isCurrent(active.task)) active.task.onSuccess?.(result);
      } else if (this.isCurrent(active.task)) {
        if (statusOf(failure) === 429 && active.task.retryCount < 2 && !this.pending) {
          active.task.retryCount++;
          this.pending = active.task;
          this.pendingReady = false;
          retryScheduled = true;
          this.armPending(active.task, 1000);
        } else {
          active.task.onError?.(failure);
        }
      }
    } finally {
      if (!retryScheduled && this.latest === active.task) this.latest = null;
      try {
        if (!this.disposed) this.onSettled?.();
      } finally {
        this.pump();
      }
    }
  }
}
