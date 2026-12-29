'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = require('./workspace.cjs');
const transport = require('./transport.cjs');

const projectRoot = path.resolve(__dirname, '../..');

class FakeClock {
    constructor() {
        this.now = 0;
        this.nextId = 1;
        this.timers = new Map();
    }

    setTimeout = (callback, delayMs = 0) => {
        const id = this.nextId++;
        this.timers.set(id, { callback, due: this.now + Math.max(0, Number(delayMs) || 0) });
        return id;
    };

    clearTimeout = id => {
        this.timers.delete(id);
    };

    advanceBy(milliseconds) {
        const target = this.now + milliseconds;
        while (true) {
            let dueId = null;
            let dueTimer = null;
            for (const [id, timer] of this.timers) {
                if (timer.due <= target && (!dueTimer || timer.due < dueTimer.due || (timer.due === dueTimer.due && id < dueId))) {
                    dueId = id;
                    dueTimer = timer;
                }
            }
            if (!dueTimer) break;
            this.timers.delete(dueId);
            this.now = dueTimer.due;
            dueTimer.callback();
        }
        this.now = target;
    }

    count() {
        return this.timers.size;
    }
}

const flush = async () => {
    for (let index = 0; index < 12; index++) await Promise.resolve();
};

async function loadTypeScriptModule(relativePath) {
    if (relativePath === 'frontend/src/lib/toolkitApi.ts') return transport.loadToolkitApi();
    const tsPath = path.join(projectRoot, 'frontend/node_modules/typescript');
    const ts = require(tsPath);
    const filePath = path.join(projectRoot, relativePath);
    const source = fs.readFileSync(filePath, 'utf8');
    const result = ts.transpileModule(source, {
        compilerOptions: {
            module: ts.ModuleKind.ESNext,
            target: ts.ScriptTarget.ES2022,
        },
        fileName: filePath,
    });
    const base64 = Buffer.from(result.outputText).toString('base64');
    return import('data:text/javascript;base64,' + base64);
}

async function assertApiDeadline(api, makeCall, label, { hangingBody = false } = {}) {
    const originalFetch = globalThis.fetch;
    const originalSetTimeout = globalThis.setTimeout;
    const originalClearTimeout = globalThis.clearTimeout;
    const clock = new FakeClock();
    let requestSignal = null;
    globalThis.setTimeout = clock.setTimeout;
    globalThis.clearTimeout = clock.clearTimeout;
    globalThis.fetch = async (_input, init = {}) => {
        requestSignal = init.signal || null;
        if (hangingBody) {
            return {
                ok: true,
                headers: new Headers({ 'Content-Type': 'image/jpeg' }),
                blob: () => new Promise(() => {}),
                json: () => new Promise(() => {}),
            };
        }
        return new Promise(() => {});
    };

    try {
        const outcome = makeCall(api).then(
            () => ({ resolved: true }),
            error => error,
        );
        await flush();
        assert(requestSignal instanceof AbortSignal, label + ' passes a deadline signal to fetch.');
        clock.advanceBy(120000);
        await flush();
        assert(requestSignal.aborted, label + ' aborts after its bounded deadline.');
        const error = await outcome;
        assert(error instanceof Error, label + ' rejects when the request or response body hangs.');
        assert.equal(error.name, 'TimeoutError', label + ' reports a timeout.');
    } finally {
        globalThis.fetch = originalFetch;
        globalThis.setTimeout = originalSetTimeout;
        globalThis.clearTimeout = originalClearTimeout;
    }
}

async function verifyApiDeadlines() {
    const api = await loadTypeScriptModule('frontend/src/lib/toolkitApi.ts');
    const file = new File([new Uint8Array([1, 2, 3])], 'synthetic.png', { type: 'image/png' });

    await assertApiDeadline(api, module => module.registerPreviewSource(file), 'Preview registration');
    await assertApiDeadline(api, module => module.requestMetadataPreview('source-a', 1, {}), 'Metadata preview');
    await assertApiDeadline(api, module => module.requestPalettePreview('source-a', 7), 'Palette preview');
    await assertApiDeadline(api, module => module.requestQrCode(new FormData()), 'QR preview');
    await assertApiDeadline(api, module => module.requestMetadataPreview('source-a', 2, {}), 'Metadata response body', { hangingBody: true });

    const originalFetch = globalThis.fetch;
    let requestSignal = null;
    globalThis.fetch = (_input, init = {}) => {
        requestSignal = init.signal || null;
        return new Promise(() => {});
    };
    try {
        const controller = new AbortController();
        const outcome = api.registerPreviewSource(file, controller.signal).then(
            () => ({ resolved: true }),
            error => error,
        );
        await flush();
        assert(requestSignal instanceof AbortSignal, 'Registration forwards an optional consumer signal.');
        controller.abort();
        await flush();
        assert(requestSignal.aborted, 'Registration aborts when its consumer no longer needs it.');
        const error = await outcome;
        assert(error instanceof Error, 'Registration rejects on consumer abort.');
        assert.equal(error.name, 'AbortError', 'Registration preserves the abort outcome.');
    } finally {
        globalThis.fetch = originalFetch;
    }
}

function makeQueue(clock, options = {}) {
    const { PreviewQueue } = options.module;
    return new PreviewQueue({
        busy: options.busy || { current: false },
        timeoutMs: options.timeoutMs ?? 50,
        timers: clock,
        onSettled: options.onSettled,
    });
}

async function verifyQueueBehavior() {
    const module = await loadTypeScriptModule('frontend/src/workspace/previewQueue.ts');
    const clock = new FakeClock();
    const busy = { current: false };
    const queue = makeQueue(clock, { module, busy });
    let active = 0;
    let maxActive = 0;
    let staleSuccesses = 0;
    let staleErrors = 0;
    let newestSuccess = null;
    let releaseOld;

    queue.schedule({
        identity: 'metadata:source-a:/metadata',
        key: 'older-edit',
        delayMs: 0,
        run: signal => new Promise(resolve => {
            let admitted = true;
            active++;
            maxActive = Math.max(maxActive, active);
            const releaseAdmission = () => {
                if (!admitted) return;
                admitted = false;
                active--;
            };
            signal.addEventListener('abort', releaseAdmission, { once: true });
            releaseOld = () => {
                releaseAdmission();
                resolve('late success');
            };
        }),
        onSuccess: () => { staleSuccesses++; },
        onError: () => { staleErrors++; },
    });
    clock.advanceBy(0);
    await flush();
    assert.equal(active, 1, 'The first remote preview starts.');
    assert.equal(busy.current, true, 'The queue owns the shared legacy admission flag while running.');

    queue.schedule({
        identity: 'palette:source-a:/palette',
        key: 'intermediate-edit',
        delayMs: 20,
        run: async () => 'intermediate result',
    });
    queue.schedule({
        identity: 'qrcode:source-a:/qr-code',
        key: 'newest-edit',
        delayMs: 10,
        run: async signal => {
            active++;
            maxActive = Math.max(maxActive, active);
            signal.addEventListener('abort', () => { active--; }, { once: true });
            await Promise.resolve();
            active--;
            return 'newest result';
        },
        onSuccess: value => { newestSuccess = value; },
    });
    await flush();
    assert.equal(active, 0, 'Superseding work aborts the old request before another preview starts.');
    releaseOld();
    await flush();
    assert.equal(staleSuccesses, 0, 'A late success from a superseded request is suppressed.');
    assert.equal(staleErrors, 0, 'A late error from a superseded request is suppressed.');
    assert.equal(maxActive, 1, 'At most one admitted remote preview is active.');
    clock.advanceBy(10);
    await flush();
    assert.equal(newestSuccess, 'newest result', 'Only the newest cross-tool edit runs.');
    assert.equal(busy.current, false, 'The shared admission flag is released after completion.');
    queue.dispose();

    const lateErrorClock = new FakeClock();
    const lateErrorQueue = makeQueue(lateErrorClock, { module });
    let rejectLateError;
    let lateErrorPublishes = 0;
    let replacementPublished = false;
    lateErrorQueue.schedule({
        identity: 'metadata:source-h:/metadata',
        key: 'late-error',
        delayMs: 0,
        run: () => new Promise((_resolve, reject) => {
            rejectLateError = () => reject(new Error('late failure'));
        }),
        onError: () => { lateErrorPublishes++; },
    });
    lateErrorClock.advanceBy(0);
    await flush();
    lateErrorQueue.schedule({
        identity: 'palette:source-h:/palette',
        key: 'replacement',
        delayMs: 0,
        run: async () => 'replacement',
        onSuccess: () => { replacementPublished = true; },
    });
    await flush();
    lateErrorClock.advanceBy(0);
    await flush();
    rejectLateError();
    await flush();
    assert.equal(lateErrorPublishes, 0, 'A late error from an aborted request cannot publish.');
    assert.equal(replacementPublished, true, 'The replacement preview runs after the stale error request is aborted.');
    lateErrorQueue.dispose();

    const retryClock = new FakeClock();
    const retryQueue = makeQueue(retryClock, { module, timeoutMs: 5000 });
    let retryCalls = 0;
    let retryResult = null;
    retryQueue.schedule({
        identity: 'metadata:source-b:/metadata',
        key: 'retry',
        delayMs: 0,
        run: async () => {
            retryCalls++;
            if (retryCalls < 3) throw Object.assign(new Error('busy'), { status: 429 });
            return 'retry succeeded';
        },
        onSuccess: value => { retryResult = value; },
    });
    retryClock.advanceBy(0);
    await flush();
    assert.equal(retryCalls, 1, 'The first 429 attempt runs once.');
    retryClock.advanceBy(999);
    await flush();
    assert.equal(retryCalls, 1, 'A 429 retry waits the full one-second interval.');
    retryClock.advanceBy(1);
    await flush();
    assert.equal(retryCalls, 2, 'The first bounded retry starts after one second.');
    retryClock.advanceBy(1000);
    await flush();
    assert.equal(retryCalls, 3, 'The second bounded retry starts after one more second.');
    assert.equal(retryResult, 'retry succeeded', 'The current result publishes after bounded 429 retries.');
    retryQueue.dispose();

    const exhaustedClock = new FakeClock();
    const exhaustedQueue = makeQueue(exhaustedClock, { module, timeoutMs: 5000 });
    let exhaustedCalls = 0;
    let exhaustedErrors = 0;
    exhaustedQueue.schedule({
        identity: 'palette:source-c:/palette',
        key: 'exhausted',
        delayMs: 0,
        run: async () => {
            exhaustedCalls++;
            throw Object.assign(new Error('still busy'), { status: 429 });
        },
        onError: error => {
            assert.equal(error.status, 429);
            exhaustedErrors++;
        },
    });
    exhaustedClock.advanceBy(0);
    await flush();
    exhaustedClock.advanceBy(1000);
    await flush();
    exhaustedClock.advanceBy(1000);
    await flush();
    assert.equal(exhaustedCalls, 3, '429 exhaustion allows exactly two retries.');
    assert.equal(exhaustedErrors, 1, '429 exhaustion publishes one final error.');
    exhaustedQueue.dispose();

    const timeoutClock = new FakeClock();
    const timeoutQueue = makeQueue(timeoutClock, { module, timeoutMs: 40 });
    let timeoutSignal = null;
    let timeoutErrors = 0;
    let lateTimeoutPublishes = 0;
    timeoutQueue.schedule({
        identity: 'qrcode:source-d:/qr-code',
        key: 'never-settles',
        delayMs: 0,
        run: signal => {
            timeoutSignal = signal;
            return new Promise(() => {});
        },
        onSuccess: () => { lateTimeoutPublishes++; },
        onError: error => {
            assert.equal(error.name, 'TimeoutError');
            timeoutErrors++;
        },
    });
    timeoutClock.advanceBy(0);
    await flush();
    assert.equal(timeoutQueue.isBusy, true, 'A hanging preview holds the queue only until its deadline.');
    timeoutClock.advanceBy(40);
    await flush();
    assert(timeoutSignal?.aborted, 'The queue aborts the timed-out request.');
    assert.equal(timeoutQueue.isBusy, false, 'A hanging request releases the shared lane at timeout.');
    assert.equal(timeoutErrors, 1, 'A timeout is reported once to the current identity.');
    assert.equal(lateTimeoutPublishes, 0, 'A timed-out request cannot publish.');
    timeoutQueue.schedule({
        identity: 'metadata:source-d:/metadata',
        key: 'after-timeout',
        delayMs: 0,
        run: async () => 'admitted after timeout',
        onSuccess: value => { newestSuccess = value; },
    });
    timeoutClock.advanceBy(0);
    await flush();
    assert.equal(newestSuccess, 'admitted after timeout', 'A later preview uses the released lane.');
    timeoutQueue.dispose();

    const invalidationClock = new FakeClock();
    const invalidationQueue = makeQueue(invalidationClock, { module, timeoutMs: 5000 });
    let invalidatedSignal = null;
    let invalidatedPublished = false;
    invalidationQueue.schedule({
        identity: 'metadata:source-e:/metadata',
        key: 'navigate-away',
        delayMs: 0,
        run: signal => {
            invalidatedSignal = signal;
            return new Promise(() => {});
        },
        onSuccess: () => { invalidatedPublished = true; },
        onError: () => { invalidatedPublished = true; },
    });
    invalidationClock.advanceBy(0);
    await flush();
    invalidationQueue.invalidateExcept('metadata:other:/metadata');
    await flush();
    assert(invalidatedSignal?.aborted, 'Navigation invalidates and aborts an active identity.');
    assert.equal(invalidationQueue.isBusy, false, 'Navigation promptly releases the shared lane.');
    assert.equal(invalidatedPublished, false, 'Invalidated work publishes neither success nor error.');
    invalidationQueue.dispose();

    const pendingInvalidationClock = new FakeClock();
    const pendingInvalidationQueue = makeQueue(pendingInvalidationClock, { module });
    let invalidatedPendingRuns = 0;
    pendingInvalidationQueue.schedule({
        identity: 'metadata:source-f:/metadata',
        key: 'invalidated-before-delay',
        delayMs: 20,
        run: async () => {
            invalidatedPendingRuns++;
            return 'should not run';
        },
    });
    pendingInvalidationQueue.invalidate('metadata:source-f:/metadata');
    pendingInvalidationClock.advanceBy(20);
    await flush();
    assert.equal(invalidatedPendingRuns, 0, 'Explicit invalidation clears pending work and its timer.');
    pendingInvalidationQueue.dispose();

    const unmountClock = new FakeClock();
    const unmountQueue = makeQueue(unmountClock, { module });
    let unmountedRuns = 0;
    unmountQueue.schedule({
        identity: 'palette:source-f:/palette',
        key: 'pending-on-unmount',
        delayMs: 10,
        run: async () => {
            unmountedRuns++;
            return 'should not run';
        },
    });
    unmountQueue.dispose();
    unmountClock.advanceBy(20);
    await flush();
    assert.equal(unmountedRuns, 0, 'Unmount disposal clears delayed previews.');

    const replayClock = new FakeClock();
    const replayQueue = makeQueue(replayClock, { module });
    let disposedMicrotaskRuns = 0;
    replayQueue.schedule({
        identity: 'palette:source-i:/palette',
        key: 'disposed-before-run-microtask',
        delayMs: 0,
        run: async () => {
            disposedMicrotaskRuns++;
            return 'should not run';
        },
    });
    replayClock.advanceBy(0);
    replayQueue.dispose();
    await flush();
    assert.equal(disposedMicrotaskRuns, 0, 'Disposal before the run microtask prevents expired work from starting.');
    assert.equal(replayQueue.isBusy, false, 'Disposal releases the shared flag after abort cleanup.');
    replayQueue.activate();
    replayQueue.schedule({
        identity: 'palette:source-i:/palette',
        key: 'replayed-setup',
        delayMs: 0,
        run: async () => {
            disposedMicrotaskRuns++;
            return 'active after setup';
        },
    });
    replayClock.advanceBy(0);
    await flush();
    assert.equal(disposedMicrotaskRuns, 1, 'A StrictMode setup replay reactivates the same queue.');
    replayQueue.dispose();

    const bridgeClock = new FakeClock();
    const bridgeBusy = { current: true };
    const bridgeQueue = makeQueue(bridgeClock, { module, busy: bridgeBusy });
    let bridgeRuns = 0;
    bridgeQueue.schedule({
        identity: 'qr:source-g:/qr-code',
        key: 'wait-for-legacy',
        delayMs: 0,
        run: async () => {
            bridgeRuns++;
            return 'ok';
        },
    });
    bridgeClock.advanceBy(0);
    await flush();
    assert.equal(bridgeRuns, 0, 'New work waits while a legacy preview owns the shared gate.');
    bridgeBusy.current = false;
    bridgeQueue.wake();
    await flush();
    assert.equal(bridgeRuns, 1, 'A legacy release wakeup admits the newest queued work.');
    bridgeQueue.dispose();

    const queueFirstClock = new FakeClock();
    const queueFirstBusy = { current: false };
    let queueFirstRelease;
    let legacyRuns = 0;
    const tryLegacyPreview = () => {
        if (queueFirstBusy.current) return;
        legacyRuns++;
    };
    const queueFirst = new module.PreviewQueue({
        busy: queueFirstBusy,
        timers: queueFirstClock,
        onSettled: tryLegacyPreview,
        timeoutMs: 5000,
    });
    queueFirst.schedule({
        identity: 'metadata:source-j:/metadata',
        key: 'new-queue-first',
        delayMs: 0,
        run: () => new Promise(resolve => { queueFirstRelease = resolve; }),
    });
    queueFirstClock.advanceBy(0);
    await flush();
    tryLegacyPreview();
    assert.equal(legacyRuns, 0, 'A legacy preview cannot enter while new queue work owns the shared gate.');
    queueFirstRelease('done');
    await flush();
    assert.equal(legacyRuns, 1, 'The legacy pending preview is woken when queue work releases the gate.');
    queueFirst.dispose();
}

async function runFocusedChecks() {
    await verifyApiDeadlines();
    await verifyQueueBehavior();
}

async function scenarioScheduler(page) {
    await runFocusedChecks();
    await workspace.scenarioCrossToolSerialization(page);
    await workspace.scenarioHeld429(page);
    console.log('Passed scheduler cases: deadline bodies, bounded retries, latest-only admission, invalidation, timeout, disposal, and legacy bridge.');
}

if (require.main === module) {
    runFocusedChecks().catch(error => {
        console.error(error.stack || error);
        process.exitCode = 1;
    });
}

module.exports = { scenarioScheduler };
