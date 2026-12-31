'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { openHome, restorePageInterceptors } = require('./harness.cjs');
const { makeTinyPngFixture } = require('./workspace.cjs');

const projectRoot = path.resolve(__dirname, '../..');

function typescriptDataUrl(filePath, importReplacements = []) {
    const ts = require(path.join(projectRoot, 'frontend/node_modules/typescript'));
    let source = fs.readFileSync(filePath, 'utf8');
    for (const [specifier, replacement] of importReplacements) {
        source = source.replaceAll(`from '${specifier}'`, `from '${replacement}'`);
        source = source.replaceAll(`from "${specifier}"`, `from '${replacement}'`);
    }
    const result = ts.transpileModule(source, {
        compilerOptions: {
            module: ts.ModuleKind.ESNext,
            target: ts.ScriptTarget.ES2022,
        },
        fileName: filePath,
    });
    return 'data:text/javascript;base64,' + Buffer.from(result.outputText).toString('base64');
}

async function loadSourceModules() {
    const responsePath = path.join(projectRoot, 'frontend/src/lib/apiResponses.ts');
    const responseUrl = typescriptDataUrl(responsePath);
    const apiPath = path.join(projectRoot, 'frontend/src/lib/toolkitApi.ts');
    const apiUrl = typescriptDataUrl(apiPath, [['./apiResponses', responseUrl]]);
    const stagedPath = path.join(projectRoot, 'frontend/src/workspace/stagedSources.ts');
    const [stagedSources, api] = await Promise.all([
        import(typescriptDataUrl(stagedPath, [['../lib/toolkitApi', apiUrl]])),
        import(apiUrl),
    ]);
    return { stagedSources, api };
}

function makeHoldTracker() {
    const held = new Map();
    const released = new Map();
    return {
        held,
        released,
        retain(sourceId) {
            held.set(sourceId, (held.get(sourceId) || 0) + 1);
            let active = true;
            return () => {
                if (!active) return;
                active = false;
                released.set(sourceId, (released.get(sourceId) || 0) + 1);
            };
        },
    };
}

async function verifyLeaseHelper() {
    const { stagedSources, api } = await loadSourceModules();
    const file = new File([new Uint8Array([1, 2, 3])], 'synthetic.png', { type: 'image/png' });
    const originalFetch = globalThis.fetch;

    try {
        for (const [status, fallback] of [[400, false], [404, false], [413, false], [429, false], [500, true], [503, true]]) {
            globalThis.fetch = async () => new Response(JSON.stringify({ error: 'Synthetic source response.' }), {
                status,
                headers: { 'Content-Type': 'application/json' },
            });
            const error = await api.registerPreviewSource(file).then(
                () => null,
                failure => failure,
            );
            assert(error instanceof Error, `The ${status} source response remains a typed request error.`);
            assert.equal(stagedSources.canFallbackToDirectUpload(error), fallback,
                `HTTP ${status} has the intended direct-upload fallback classification.`);
        }

        assert.equal(stagedSources.canFallbackToDirectUpload(new TypeError('Synthetic fetch outage.')), true,
            'A browser fetch network failure can use the direct upload path.');
        const timeout = new Error('Synthetic bounded registration timeout.');
        timeout.name = 'TimeoutError';
        assert.equal(stagedSources.canFallbackToDirectUpload(timeout), true,
            'A bounded registration timeout can use the direct upload path.');
        const cancelled = new Error('Synthetic cancellation.');
        cancelled.name = 'AbortError';
        assert.equal(stagedSources.canFallbackToDirectUpload(cancelled), false,
            'Cancellation is not converted into a direct upload.');

        const tracker = makeHoldTracker();
        let submissions = 0;
        let refreshes = 0;
        const value = await stagedSources.withSourceHolds(
            ['source-old-a', 'source-old-a', null, 'source-old-b'],
            tracker.retain,
            async ids => {
                submissions += 1;
                if (submissions === 1) {
                    globalThis.fetch = async () => new Response(JSON.stringify({ error: 'Synthetic unknown source.' }), {
                        status: 404,
                        headers: { 'Content-Type': 'application/json' },
                    });
                    await api.registerPreviewSource(file);
                }
                assert.deepEqual(ids, ['source-new-a', 'source-new-a', null, null],
                    'A bounded refresh preserves duplicate positions and direct-upload nulls.');
                return 'accepted';
            },
            async ids => {
                refreshes += 1;
                assert.equal(tracker.released.get('source-old-a'), 1,
                    'The first unique hold is released before refresh starts.');
                assert.equal(tracker.released.get('source-old-b'), 1,
                    'Every old unique hold is released before refresh starts.');
                assert.deepEqual(ids, ['source-old-a', 'source-old-a', null, 'source-old-b']);
                return ['source-new-a', 'source-new-a', null, null];
            },
        );
        assert.equal(value, 'accepted');
        assert.equal(submissions, 2, 'One unknown source permits one retry.');
        assert.equal(refreshes, 1, 'One unknown source permits one refresh.');
        assert.equal(tracker.held.get('source-old-a'), 1, 'Duplicate source IDs acquire one hold.');
        assert.equal(tracker.held.get('source-old-b'), 1, 'A second unique source acquires one hold.');
        assert.equal(tracker.held.get('source-new-a'), 1, 'The replacement source acquires one hold.');
        assert.equal(tracker.released.get('source-new-a'), 1, 'The replacement hold is released after acceptance.');

        const repeatedTracker = makeHoldTracker();
        let repeatedSubmissions = 0;
        let repeatedRefreshes = 0;
        let repeated404s = 0;
        globalThis.fetch = async () => {
            repeated404s += 1;
            return new Response(JSON.stringify({ error: 'Synthetic source remains unknown.' }), {
                status: 404,
                headers: { 'Content-Type': 'application/json' },
            });
        };
        await assert.rejects(
            stagedSources.withSourceHolds(
                ['source-expired'],
                repeatedTracker.retain,
                async () => {
                    repeatedSubmissions += 1;
                    return api.registerPreviewSource(file);
                },
                async () => {
                    repeatedRefreshes += 1;
                    return ['source-replacement'];
                },
            ),
            error => api.isApiRequestError(error) && error.status === 404,
            'A repeated unknown source is surfaced after one refresh.',
        );
        assert.equal(repeatedSubmissions, 2, 'Repeated expiry does not create a third submission.');
        assert.equal(repeatedRefreshes, 1, 'Repeated expiry does not create a second refresh.');
        assert.equal(repeated404s, 2, 'Both unknown-source responses are typed by the shared transport module.');
        assert.equal(repeatedTracker.released.get('source-expired'), 1, 'The original hold is released once.');
        assert.equal(repeatedTracker.released.get('source-replacement'), 1, 'The replacement hold is released once.');

        let direct404Refreshes = 0;
        let direct404Submissions = 0;
        globalThis.fetch = async () => new Response(JSON.stringify({ error: 'Synthetic direct-only unknown source.' }), {
            status: 404,
            headers: { 'Content-Type': 'application/json' },
        });
        const direct404 = await api.registerPreviewSource(file).catch(error => error);
        assert(api.isApiRequestError(direct404) && direct404.status === 404, 'The direct-only unknown source is a real typed transport error.');
        await assert.rejects(stagedSources.withSourceHolds(
            [null],
            makeHoldTracker().retain,
            async () => {
                direct404Submissions += 1;
                throw direct404;
            },
            async ids => {
                direct404Refreshes += 1;
                return ids;
            },
        ), error => error === direct404, 'A direct-only 404 is surfaced without staging recovery.');
        assert.equal(direct404Submissions, 1, 'A direct-only 404 does not resubmit.');
        assert.equal(direct404Refreshes, 0, 'A 404 without a staged handle does not trigger registration.');

        const busyTracker = makeHoldTracker();
        let busySubmissions = 0;
        let busyRefreshes = 0;
        globalThis.fetch = async () => new Response(JSON.stringify({ error: 'Synthetic busy response.' }), {
            status: 429,
            headers: { 'Content-Type': 'application/json' },
        });
        const busy = await api.registerPreviewSource(file).catch(error => error);
        assert(api.isApiRequestError(busy) && busy.status === 429, 'Busy uses the typed transport error.');
        await assert.rejects(stagedSources.withSourceHolds(
            ['source-busy'],
            busyTracker.retain,
            async () => {
                busySubmissions += 1;
                throw busy;
            },
            async ids => {
                busyRefreshes += 1;
                return ids;
            },
        ), error => error === busy, 'Busy remains a typed error.');
        assert.equal(busySubmissions, 1, 'Busy does not retry the submission.');
        assert.equal(busyRefreshes, 0, 'Busy does not refresh a source.');
        assert.equal(busyTracker.released.get('source-busy'), 1, 'Busy releases its hold once.');
    } finally {
        globalThis.fetch = originalFetch;
    }
}

async function openBorderWithFiles(page, names) {
    await openHome(page);
    await page.click('[data-testid=tool-card-border]');
    await page.until(
        () => page.evaluate("location.pathname === '/border' && !!document.querySelector('[data-testid=dock-file-input]')"),
        'Border workspace',
    );
    const files = [];
    for (const [index, name] of names.entries()) {
        const folder = path.join(page.temporaryRoot, 'source-holds-fixtures', String(index));
        fs.mkdirSync(folder, { recursive: true });
        const filePath = path.join(folder, name);
        fs.writeFileSync(filePath, makeTinyPngFixture());
        files.push(filePath);
    }
    await page.setFiles(files);
    for (const name of new Set(names)) {
        await page.until(
            () => page.evaluate(`!!document.querySelector('button[aria-label="Select ${name}"]')`),
            `synthetic Border source ${name}`,
        );
    }
    await page.delay(150);
    assert.equal(await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/preview-sources').length"), 0,
        'Local PNG previews do not stage sources before Generate.');
}

async function selectBorderSource(page, name, index = 0) {
    await page.evaluate(`(() => {
        const matches = document.querySelectorAll('button[aria-label="Select ${name}"]');
        matches[${index}]?.click();
    })()`);
    await page.until(
        () => page.evaluate(`document.querySelectorAll('button[aria-label="Select ${name}"]')[${index}]?.parentElement?.className.includes('scale-105')`),
        `selected Border source ${name}`,
    );
}

async function waitForBorderJob(page, previousCount = 0) {
    const jobId = await page.until(
        () => page.evaluate(`(() => {
            const requests = window.toolkitRequests.filter(request => request.url === '/white-border');
            return requests.length > ${previousCount} ? requests.at(-1).response?.id || '' : '';
        })()`),
        'accepted Border job',
    );
    await page.until(
        () => page.evaluate(`window.toolkitRequests.some(request => request.response?.id === ${JSON.stringify(jobId)} && request.response?.status === 'succeeded') || window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/jobs/${jobId}`)} && request.response?.status === 'succeeded')`),
        'completed Border job',
    );
    return jobId;
}

async function scenarioBorderSerializedRegistration(page) {
    await openBorderWithFiles(page, ['same-name.png', 'same-name.png']);
    await page.evaluate(`(() => {
        const state = { calls: 0, active: 0, maxActive: 0, startedAt: 0, finishedAt: 0, firstReady: false, releaseFirst: null };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsSerial = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url !== '/api/preview-sources' || init.method !== 'POST') return previousFetch(input, init);
            state.calls += 1;
            const call = state.calls;
            state.active += 1;
            state.maxActive = Math.max(state.maxActive, state.active);
            if (call === 1) state.startedAt = performance.now();
            const response = await previousFetch(input, init);
            if (call === 1) {
                state.firstReady = true;
                await new Promise(resolve => { state.releaseFirst = resolve; });
            }
            state.active -= 1;
            state.finishedAt = performance.now();
            return response;
        };
    })()`);
    try {
        await page.evaluate("document.querySelector('[data-testid=border-live-preview] img')?.dispatchEvent(new Event('error'))");
        await page.until(() => page.evaluate('window.__sourceHoldsSerial?.firstReady'), 'selected-source preview registration response');
        await page.click('[data-testid=generate-all]');
        await page.delay(100);
        const heldBatch = await page.evaluate('({ calls: window.__sourceHoldsSerial.calls, active: window.__sourceHoldsSerial.active, maxActive: window.__sourceHoldsSerial.maxActive })');
        assert.equal(heldBatch.calls, 1, `Concurrent preview and Generate dedupe the active ID and queue other IDs: ${JSON.stringify(heldBatch)}.`);
        assert.equal(heldBatch.active, 1, `At most one source registration is active per workspace: ${JSON.stringify(heldBatch)}.`);
        assert.equal(heldBatch.maxActive, 1, `Concurrent Border admission never overlaps registrations: ${JSON.stringify(heldBatch)}.`);
        await page.evaluate('window.__sourceHoldsSerial.releaseFirst()');
        const jobId = await waitForBorderJob(page);
        const result = await page.evaluate(`(() => {
            const registrations = window.toolkitRequests.filter(request => request.url === '/api/preview-sources');
            const submission = window.toolkitRequests.filter(request => request.url === '/white-border').at(-1);
            const payload = JSON.parse(submission.form.payload);
            return {
                registrations: registrations.length,
                registeredIds: registrations.map(request => request.response.source_id),
                clientIds: payload.clientImageIds,
                sourceIds: payload.sourceIds,
                directFiles: submission.form.images ? 1 : 0,
                active: window.__sourceHoldsSerial.maxActive,
                elapsedMs: window.__sourceHoldsSerial.finishedAt - window.__sourceHoldsSerial.startedAt,
            };
        })()`);
        assert.equal(result.registrations, 2, 'The two same-name browser sources each register once.');
        assert.equal(new Set(result.clientIds).size, 2, 'Duplicate display names retain distinct browser identities.');
        assert.deepEqual(result.sourceIds, result.registeredIds, 'Staged source IDs stay in client file order.');
        assert.equal(new Set(result.sourceIds).size, 2, 'The mixed manifest has one distinct handle per source.');
        assert.equal(result.directFiles, 0, 'Successfully staged inputs are not redundantly uploaded in the job request.');
        assert.equal(result.active, 1, 'The measured registration concurrency is one.');
        assert(result.elapsedMs >= 80, 'The delayed serial batch duration includes the held registration response.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log(`Passed serialized Border admission and per-ID dedup: 2 registrations, 1 active maximum, 0 redundant multipart files, ${result.elapsedMs.toFixed(1)} ms.`);
        assert(jobId);
    } finally {
        await page.evaluate('window.__sourceHoldsSerial?.releaseFirst?.()');
        await restorePageInterceptors(page);
    }
}

async function scenarioBorderLeaseBeforePolling(page) {
    const fileName = 'remove-during-submit.png';
    await openBorderWithFiles(page, [fileName]);
    await page.evaluate(`(() => {
        const state = { ready: false, release: null, jobId: null, sourceId: null, pollAttempts: 0 };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsSubmit = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url.startsWith('/api/jobs/')) {
                state.pollAttempts += 1;
                const entry = { url, form: null, payload: null, done: true, status: 503, response: { error: 'Synthetic poll interruption.' } };
                window.toolkitRequests.push(entry);
                return new Response(JSON.stringify(entry.response), {
                    status: entry.status,
                    headers: { 'Content-Type': 'application/json' },
                });
            }
            if (url !== '/white-border' || init.method !== 'POST') return previousFetch(input, init);
            const response = await previousFetch(input, init);
            const job = await response.clone().json();
            const payload = JSON.parse(init.body.get('payload'));
            state.jobId = job.id;
            state.sourceId = payload.sourceIds[0];
            state.ready = true;
            await new Promise(resolve => { state.release = resolve; });
            const queued = { ...job, status: 'queued', outputs: [], preview_urls: [], image_urls: [], download_filenames: [] };
            return new Response(JSON.stringify(queued), {
                status: response.status,
                headers: { 'Content-Type': 'application/json' },
            });
        };
    })()`);
    try {
        await page.click('[data-testid=generate-selected]');
        await page.until(() => page.evaluate('window.__sourceHoldsSubmit?.ready'), 'Border submission accepted and response held');
        const sourceId = await page.evaluate('window.__sourceHoldsSubmit.sourceId');
        assert(sourceId, 'The held submission uses a staged source.');
        await page.evaluate(`document.querySelector('button[aria-label="Remove ${fileName}"]')?.click()`);
        await page.until(
            () => page.evaluate(`!document.querySelector('button[aria-label="Remove ${fileName}"]')`),
            'source removed while its submit lease is active',
        );
        const deletesBeforeResponse = await page.evaluate(`window.toolkitRequests.filter(request => request.url === ${JSON.stringify(`/api/preview-sources/${sourceId}`)}).length`);
        assert.equal(deletesBeforeResponse, 0, 'Removal defers remote release while the submission owns a hold.');
        await page.evaluate('window.__sourceHoldsSubmit.release()');
        const jobId = await page.evaluate('window.__sourceHoldsSubmit.jobId');
        await page.until(
            () => page.evaluate(`window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/preview-sources/${sourceId}`)}) && window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/jobs/${jobId}`)})`),
            'source release and interrupted first job poll',
        );
        const order = await page.evaluate(`(() => {
            const requests = window.toolkitRequests;
            const release = requests.findIndex(request => request.url === ${JSON.stringify(`/api/preview-sources/${sourceId}`)});
            const pollPrefix = '/api/jobs/';
            const poll = requests.findIndex(request => request.url.startsWith(pollPrefix));
            return { release, poll, deleteCount: requests.filter(request => request.url === ${JSON.stringify(`/api/preview-sources/${sourceId}`)}).length };
        })()`);
        assert.equal(order.deleteCount, 1, 'The removed source is released exactly once after the submit response.');
        assert(order.release >= 0 && order.poll >= 0, 'Both the deferred release and the job poll were issued.');
        assert(order.release < order.poll, 'The client source hold ends before job polling begins.');
        await page.until(
            () => page.evaluate("document.body.innerText.includes('Synthetic poll interruption.')"),
            'visible polling interruption',
        );
        assert.equal(await page.evaluate('window.__sourceHoldsSubmit.pollAttempts'), 1, 'The interrupted status request is not retried as a submission.');
        assert.equal(await page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length"), 1,
            'Polling interruption never resends the accepted Border job.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed remove-during-submit lease and interrupted poll: one deferred DELETE before one failed poll, no resubmission.');
    } finally {
        await page.evaluate('window.__sourceHoldsSubmit?.release?.()');
        await restorePageInterceptors(page);
    }
}

async function scenarioBorderRemovalBeforeQueuedRegistration(page) {
    const keepName = 'first-registration.png';
    const removedName = 'removed-before-registration.png';
    await openBorderWithFiles(page, [keepName, removedName]);
    await page.evaluate(`(() => {
        const state = { calls: 0, firstReady: false, releaseFirst: null };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsRemovedQueued = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url !== '/api/preview-sources' || init.method !== 'POST') return previousFetch(input, init);
            state.calls += 1;
            const call = state.calls;
            const response = await previousFetch(input, init);
            if (call === 1) {
                state.firstReady = true;
                await new Promise(resolve => { state.releaseFirst = resolve; });
            }
            return response;
        };
    })()`);
    try {
        await page.click('[data-testid=generate-all]');
        await page.until(() => page.evaluate('window.__sourceHoldsRemovedQueued?.firstReady'), 'first registration response is held');
        await page.evaluate(`document.querySelector('button[aria-label="Remove ${removedName}"]')?.click()`);
        await page.until(
            () => page.evaluate(`!document.querySelector('button[aria-label="Remove ${removedName}"]')`),
            'second source removed before its queued registration begins',
        );
        await page.evaluate('window.__sourceHoldsRemovedQueued.releaseFirst()');
        await page.until(
            () => page.evaluate("document.body.innerText.includes('The image was removed before it could be submitted.')"),
            'removed queued source cancels the batch',
        );
        const result = await page.evaluate(`({
            registrations: window.toolkitRequests.filter(request => request.url === '/api/preview-sources').length,
            calls: window.__sourceHoldsRemovedQueued.calls,
            submissions: window.toolkitRequests.filter(request => request.url === '/white-border').length,
        })`);
        assert.equal(result.calls, 1, 'The removed source never starts a registration after the active one.');
        assert.equal(result.registrations, 1, 'Only the retained first source is registered.');
        assert.equal(result.submissions, 0, 'The removed original is not sent as a direct multipart file.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed removal before queued registration: 1 registration, no Border submit or direct upload.');
    } finally {
        await page.evaluate('window.__sourceHoldsRemovedQueued?.releaseFirst?.()');
        await restorePageInterceptors(page);
    }
}

async function scenarioBorderRemovalDuringRegistrationResponse(page) {
    const fileName = 'removed-during-registration.png';
    await openBorderWithFiles(page, [fileName]);
    await page.evaluate(`(() => {
        const state = { ready: false, release: null, sourceId: null };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsRemovedRegistration = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url !== '/api/preview-sources' || init.method !== 'POST') return previousFetch(input, init);
            const response = await previousFetch(input, init);
            state.sourceId = await response.clone().json().then(body => body.source_id);
            state.ready = true;
            await new Promise(resolve => { state.release = resolve; });
            return response;
        };
    })()`);
    try {
        await page.click('[data-testid=generate-selected]');
        await page.until(() => page.evaluate('window.__sourceHoldsRemovedRegistration?.ready'), 'registration response is held');
        const sourceId = await page.evaluate('window.__sourceHoldsRemovedRegistration.sourceId');
        await page.evaluate(`document.querySelector('button[aria-label="Remove ${fileName}"]')?.click()`);
        await page.until(
            () => page.evaluate(`!document.querySelector('button[aria-label="Remove ${fileName}"]')`),
            'source removed while its registration response is held',
        );
        await page.evaluate('window.__sourceHoldsRemovedRegistration.release()');
        await page.until(
            () => page.evaluate("document.body.innerText.includes('The image was removed before it could be submitted.')"),
            'late registration cannot restore a removed source or submit its File',
        );
        const result = await page.evaluate(`({
            registrationRequests: window.toolkitRequests.filter(request => request.url === '/api/preview-sources').length,
            releases: window.toolkitRequests.filter(request => request.url === ${JSON.stringify(`/api/preview-sources/${sourceId}`)}).length,
            submissions: window.toolkitRequests.filter(request => request.url === '/white-border').length,
        })`);
        assert.equal(result.registrationRequests, 1, 'The late response came from one registration attempt.');
        assert.equal(result.releases, 1, 'The remote handle created for the removed source is released once.');
        assert.equal(result.submissions, 0, 'The removed original is never resent directly.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed removal during registration response: one cleanup DELETE and no direct Border upload.');
    } finally {
        await page.evaluate('window.__sourceHoldsRemovedRegistration?.release?.()');
        await restorePageInterceptors(page);
    }
}

async function scenarioBorderFallbackClassification(page) {
    const names = ['available-after-503.png', 'staged-after-503.png', 'bad-request.png', 'too-large.png', 'busy.png'];
    await openBorderWithFiles(page, names.slice(0, 2));
    await page.evaluate(`(() => {
        const statusByName = new Map([
            ['available-after-503.png', 503],
            ['bad-request.png', 400],
            ['too-large.png', 413],
            ['busy.png', 429],
        ]);
        const state = { calls: [] };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsFallback = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            const image = init.body instanceof FormData ? init.body.get('image') : null;
            if (url !== '/api/preview-sources' || init.method !== 'POST' || !image) return previousFetch(input, init);
            const status = statusByName.get(image.name);
            if (!status) return previousFetch(input, init);
            state.calls.push({ name: image.name, status });
            return new Response(JSON.stringify({ error: 'Synthetic registration rejection ' + status + '.' }), {
                status,
                headers: { 'Content-Type': 'application/json' },
            });
        };
    })()`);
    try {
        await page.click('[data-testid=generate-all]');
        const fallbackJobId = await waitForBorderJob(page);
        const fallback = await page.evaluate(`(() => {
            const request = window.toolkitRequests.filter(item => item.url === '/white-border').at(-1);
            const registrations = window.toolkitRequests.filter(item => item.url === '/api/preview-sources');
            return {
                payload: JSON.parse(request.form.payload),
                imageName: request.form.images?.name,
                registeredIds: registrations.map(item => item.response.source_id),
            };
        })()`);
        assert.deepEqual(fallback.payload.sourceIds, [null, fallback.registeredIds[0]],
            'A mixed batch retains its null placeholder and staged source in client file order.');
        assert.equal(new Set(fallback.payload.clientImageIds).size, 2, 'The mixed batch keeps distinct browser identities.');
        assert.equal(fallback.imageName, names[0], 'The eligible availability failure uses exactly its matching File.');
        assert.equal(fallback.registeredIds.length, 1, 'The healthy second source stages once.');
        assert(fallbackJobId);

        const extraFiles = [];
        for (const [index, name] of names.slice(2).entries()) {
            const folder = path.join(page.temporaryRoot, 'source-holds-fixtures', String(index + 2));
            fs.mkdirSync(folder, { recursive: true });
            const filePath = path.join(folder, name);
            fs.writeFileSync(filePath, makeTinyPngFixture());
            extraFiles.push(filePath);
        }
        await page.setFiles(extraFiles);
        for (const name of names.slice(2)) {
            await page.until(
                () => page.evaluate(`!!document.querySelector('button[aria-label="Select ${name}"]')`),
                `synthetic Border source ${name}`,
            );
        }
        const startSubmissions = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length");
        for (const [index, status] of [[2, 400], [3, 413], [4, 429]]) {
            await selectBorderSource(page, names[index]);
            await page.click('[data-testid=generate-selected]');
            await page.until(
                () => page.evaluate(`document.body.innerText.includes(${JSON.stringify(`Synthetic registration rejection ${status}.`)})`),
                `visible typed staging rejection ${status}`,
            );
            await page.delay(status === 429 ? 1100 : 100);
            assert.equal(
                await page.evaluate(`window.toolkitRequests.filter(request => request.url === '/white-border').length`),
                startSubmissions,
                `HTTP ${status} does not resend its rejected file through direct multipart.`,
            );
        }
        const result = await page.evaluate('window.__sourceHoldsFallback.calls');
        assert.deepEqual(result, [
            { name: names[0], status: 503 },
            { name: names[2], status: 400 },
            { name: names[3], status: 413 },
            { name: names[4], status: 429 },
        ], 'Each failing source registration is attempted once and keeps its typed status.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed typed Border fallback: 503 used one direct file; 400, 413 and 429 produced no submit transfer.');
    } finally {
        await restorePageInterceptors(page);
    }
}

async function scenarioBorderUnknownSourceRecovery(page) {
    const fileName = 'one-refresh.png';
    await openBorderWithFiles(page, [fileName]);
    await page.evaluate(`(() => {
        const state = { submits: 0 };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsUnknown = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url === '/white-border' && init.method === 'POST' && state.submits++ === 0) {
                return new Response(JSON.stringify({ error: 'Synthetic unknown staged source.' }), {
                    status: 404,
                    headers: { 'Content-Type': 'application/json' },
                });
            }
            return previousFetch(input, init);
        };
    })()`);
    try {
        await page.click('[data-testid=generate-selected]');
        const jobId = await waitForBorderJob(page);
        const result = await page.evaluate(`(() => {
            const registrations = window.toolkitRequests.filter(request => request.url === '/api/preview-sources');
            const submission = window.toolkitRequests.filter(request => request.url === '/white-border').at(-1);
            return {
                registrations: registrations.length,
                registeredIds: registrations.map(request => request.response.source_id),
                sourceIds: JSON.parse(submission.form.payload).sourceIds,
                submitAttempts: window.__sourceHoldsUnknown.submits,
            };
        })()`);
        assert.equal(result.registrations, 2, 'One unknown source leads to one forced re-registration.');
        assert.equal(result.submitAttempts, 2, 'One unknown source leads to one retry submission.');
        assert.notEqual(result.registeredIds[0], result.registeredIds[1], 'The refresh uses a replacement remote handle.');
        assert.deepEqual(result.sourceIds, [result.registeredIds[1]], 'The retried manifest uses the refreshed handle.');
        assert(jobId);
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed unknown-source recovery: 1 refresh, 2 registrations, 2 submissions, no extra transfer.');
    } finally {
        await restorePageInterceptors(page);
    }
}

async function scenarioBorderRepeatedUnknownSource(page) {
    const fileName = 'repeated-expiry.png';
    await openBorderWithFiles(page, [fileName]);
    await page.evaluate(`(() => {
        const state = { submits: 0 };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__sourceHoldsRepeatedUnknown = state;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url === '/white-border' && init.method === 'POST') {
                state.submits += 1;
                return new Response(JSON.stringify({ error: 'Synthetic source still unavailable.' }), {
                    status: 404,
                    headers: { 'Content-Type': 'application/json' },
                });
            }
            return previousFetch(input, init);
        };
    })()`);
    try {
        await page.click('[data-testid=generate-selected]');
        await page.until(
            () => page.evaluate("document.body.innerText.includes('Synthetic source still unavailable.')"),
            'visible repeated unknown-source error',
        );
        await page.delay(100);
        const result = await page.evaluate(`({
            registrations: window.toolkitRequests.filter(request => request.url === '/api/preview-sources').length,
            submits: window.__sourceHoldsRepeatedUnknown.submits,
            directSubmits: window.toolkitRequests.filter(request => request.url === '/white-border').length,
        })`);
        assert.equal(result.registrations, 2, 'Repeated expiry does not register a third source.');
        assert.equal(result.submits, 2, 'Repeated expiry does not submit a third time.');
        assert.equal(result.directSubmits, 0, 'Repeated unknown handles do not silently switch to an unplanned direct upload.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed repeated unknown-source bound: one refresh and one retry, then a visible error.');
    } finally {
        await restorePageInterceptors(page);
    }
}

module.exports = {
    scenarioBorderFallbackClassification,
    scenarioBorderLeaseBeforePolling,
    scenarioBorderRemovalBeforeQueuedRegistration,
    scenarioBorderRemovalDuringRegistrationResponse,
    scenarioBorderRepeatedUnknownSource,
    scenarioBorderSerializedRegistration,
    scenarioBorderUnknownSourceRecovery,
};

if (require.main === module) {
    verifyLeaseHelper().then(() => {
        console.log('Passed source-hold helper checks: deduplicated release, 404 recovery, repeated-expiry bound, busy cleanup, and typed fallback.');
    }).catch(error => {
        console.error(error);
        process.exitCode = 1;
    });
}
