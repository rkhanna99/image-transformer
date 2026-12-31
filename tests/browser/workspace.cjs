'use strict';

// Workspace cases and fixtures. Exported scenario functions use the
// scenario<Name> convention; helper exports are not part of scenario discovery.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { openHome, restorePageInterceptors } = require('./harness.cjs');

async function uploadSource(page, temporaryRoot, fileName, bytes = makeTinyPngFixture()) {
    const fixtureRoot = path.join(temporaryRoot, 'fixtures');
    fs.mkdirSync(fixtureRoot, { recursive: true });
    const filePath = path.join(fixtureRoot, fileName);
    fs.writeFileSync(filePath, bytes);
    await page.setFiles([filePath]);
    return filePath;
}

async function openMetadataWithSource(page, temporaryRoot, fileName) {
    await openHome(page);
    const initialJobs = await previewJobCount(page);
    await page.click('[data-testid=tool-card-metadata]');
    await page.until(
        () => page.evaluate("location.pathname === '/metadata' && !!document.querySelector('[data-testid=dock-file-input]')"),
        'Metadata workspace',
    );
    await uploadSource(page, temporaryRoot, fileName);
    const photoName = path.parse(fileName).name;
    await page.until(() => page.evaluate(`
        window.toolkitRequests.some(request => request.url === '/api/preview-sources' && request.response?.source_id) &&
        window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === ${JSON.stringify(photoName)}) &&
        document.querySelector('.preview-panel img')?.src.startsWith('blob:')
    `), `initial Metadata preview for ${photoName}`);
    return initialJobs;
}

async function installHeldMetadataResponse(page, photoName, { status = 200, followPhotoName = null } = {}) {
    await page.evaluate(`(() => {
        const state = {
            photoName: ${JSON.stringify(photoName)},
            followPhotoName: ${JSON.stringify(followPhotoName)},
            status: ${JSON.stringify(status)},
            started: false,
            responseReady: false,
            responseStatus: null,
            responseBytes: null,
            latestResponseStatus: null,
            latestResponseBytes: null,
            syntheticStatus: null,
            calls: 0,
            used: false,
            release: null,
        };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__scenarioHeldMetadata = state;
        window.fetch = async (input, init = {}) => {
            const requestUrl = typeof input === 'string' ? input : input.url;
            let payload = null;
            if (typeof init.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
            if (requestUrl === '/api/previews/metadata' && payload?.settings?.photoName === state.followPhotoName) {
                const response = await previousFetch(input, init);
                state.latestResponseStatus = response.status;
                state.latestResponseBytes = Array.from(new Uint8Array(await response.clone().arrayBuffer()));
                return response;
            }
            const matches = requestUrl === '/api/previews/metadata' && payload?.settings?.photoName === state.photoName && !state.used;
            if (!matches) return previousFetch(input, init);

            state.used = true;
            state.calls += 1;
            state.started = true;
            const held = new Promise(resolve => { state.release = resolve; });
            if (state.status === 429) {
                state.syntheticStatus = 429;
                state.responseReady = true;
                await held;
                return new Response(JSON.stringify({ error: 'Preview capacity is busy.' }), {
                    status: 429,
                    headers: { 'Content-Type': 'application/json', 'Retry-After': '1' },
                });
            }

            const response = await previousFetch(input, init);
            state.responseStatus = response.status;
            state.responseBytes = Array.from(new Uint8Array(await response.clone().arrayBuffer()));
            state.responseReady = true;
            await held;
            return response;
        };
    })()`);
}

async function waitForHeldMetadata(page) {
    await page.until(
        () => page.evaluate("window.__scenarioHeldMetadata?.started && window.__scenarioHeldMetadata.responseReady && typeof window.__scenarioHeldMetadata.release === 'function'"),
        'controlled Metadata response',
    );
}

async function releaseHeldMetadata(page) {
    await page.evaluate('window.__scenarioHeldMetadata?.release?.()');
}

async function restoreHeldMetadataFetch(page) {
    await page.evaluate(`(() => {
        const state = window.__scenarioHeldMetadata;
        if (!state) return;
        state.release?.();
        window.fetch = state.previousFetch;
        delete window.__scenarioHeldMetadata;
    })()`);
}

async function withHeldMetadataResponse(page, photoName, options, action) {
    await installHeldMetadataResponse(page, photoName, options);
    try {
        return await action();
    } finally {
        await restoreHeldMetadataFetch(page);
    }
}

async function previewJobCount(page) {
    const response = await fetch(page.origin + '/__test__/preview-metrics');
    assert(response.ok, 'The browser test server exposes preview metrics.');
    const metrics = await response.json();
    assert(Number.isInteger(metrics.jobs), 'Preview metrics include a numeric job count.');
    return metrics.jobs;
}

async function assertNoScenarioJobs(page, initialJobs) {
    assert.equal(await previewJobCount(page) - initialJobs, 0, 'Preview-only scenarios do not create saved jobs.');
    if (!page.serverOwned) return;
    const jobsRoot = path.join(page.temporaryRoot, 'jobs');
    assert(fs.existsSync(jobsRoot), 'The owned Flask server created its isolated job store.');
    assert.deepEqual(fs.readdirSync(jobsRoot), [], 'Preview-only scenarios leave the isolated job store empty.');
}

async function scenarioLatestEdit(page) {
    const initialJobs = await openMetadataWithSource(page, page.temporaryRoot, 'latest.png');
    await page.click('[data-testid=metadata-style-card]');
    await page.until(() => page.evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.overlayStyle === 'card') && !document.body.innerText.includes('Updating live preview…')"), 'Card preview before latest-edit race');
    const previousImageUrl = await page.evaluate("document.querySelector('.preview-panel img')?.src || ''");
    const requestsBefore = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length");

    await withHeldMetadataResponse(page, 'Superseded draft', { followPhotoName: 'Latest isolated draft' }, async () => {
        await page.setInput('[data-testid=metadata-title]', 'Superseded draft');
        await waitForHeldMetadata(page);
        await page.setInput('[data-testid=metadata-title]', 'Latest isolated draft');
        await page.delay(350);
        const heldRequests = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length");
        assert.equal(heldRequests, requestsBefore + 1, 'Only the active edit reaches the server while its response is held.');
        assert.equal(await page.evaluate("window.toolkitRequests.some(request => request.payload?.settings?.photoName === 'Latest isolated draft')"), false);

        await releaseHeldMetadata(page);
        await page.until(() => page.evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'Latest isolated draft')"), 'latest Metadata response after the held success');
        await page.until(() => page.evaluate(`
            document.querySelector('.preview-panel img')?.src.startsWith('blob:') &&
            document.querySelector('.preview-panel img')?.src !== ${JSON.stringify(previousImageUrl)} &&
            !document.body.innerText.includes('Updating live preview…')
        `), 'latest Metadata image after the obsolete success');
        const previewProof = await page.evaluate(`(async () => {
            const state = window.__scenarioHeldMetadata;
            const visibleUrl = document.querySelector('.preview-panel img')?.src;
            if (!visibleUrl?.startsWith('blob:')) return null;
            const visibleBytes = Array.from(new Uint8Array(await (await fetch(visibleUrl)).arrayBuffer()));
            const matches = (expected) => Array.isArray(expected) && expected.length === visibleBytes.length && expected.every((byte, index) => byte === visibleBytes[index]);
            return {
                staleLength: state.responseBytes?.length || 0,
                newestLength: state.latestResponseBytes?.length || 0,
                newestStatus: state.latestResponseStatus,
                matchesStale: matches(state.responseBytes),
                matchesNewest: matches(state.latestResponseBytes),
            };
        })()`);
        assert(previewProof, 'A visible Metadata preview is available for byte comparison.');
        assert(previewProof.staleLength > 0, 'The held superseded response body was captured.');
        assert(previewProof.newestLength > 0, 'The newest response body was captured.');
        assert.equal(previewProof.newestStatus, 200);
        assert.equal(previewProof.matchesStale, false, 'The visible image is not the held superseded response bytes.');
        assert.equal(previewProof.matchesNewest, true, 'The visible image exactly matches the newest response bytes.');
    });

    assert.equal(await page.evaluate('window.fetch === window.__harnessRequestLoggerFetch'), true);
    assert.equal(await page.evaluate('window.__scenarioHeldMetadata === undefined'), true);
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    await assertNoScenarioJobs(page, initialJobs);
    console.log('Passed isolated latest-edit case: the late old success did not replace the newest preview.');
}

async function scenarioCrossToolSerialization(page) {
    const initialJobs = await openMetadataWithSource(page, page.temporaryRoot, 'serialize.png');
    const paletteRequestsBefore = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/palette').length");

    await withHeldMetadataResponse(page, 'Held cross-tool draft', {}, async () => {
        await page.setInput('[data-testid=metadata-title]', 'Held cross-tool draft');
        await waitForHeldMetadata(page);
        await page.click('[data-testid=nav-palette]');
        await page.until(() => page.evaluate("location.pathname === '/palette' && !!document.querySelector('[data-testid=palette-generate]')"), 'Palette workspace during held Metadata response');
        await page.delay(400);
        assert.equal(
            await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/palette').length"),
            paletteRequestsBefore,
            'Palette waits while the Metadata preview owns the single remote slot.',
        );

        await releaseHeldMetadata(page);
        await page.until(() => page.evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200 && request.payload?.count === 7)"), 'Palette preview after Metadata releases the remote slot');
    });

    assert.equal(
        await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/palette').length"),
        paletteRequestsBefore + 1,
        'Exactly one current Palette preview follows the held Metadata response.',
    );
    assert.equal(await page.evaluate('window.fetch === window.__harnessRequestLoggerFetch'), true);
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    await assertNoScenarioJobs(page, initialJobs);
    console.log('Passed isolated cross-tool serialization case: Palette resumed after Metadata released the remote slot.');
}

async function scenarioHeld429(page) {
    const initialJobs = await openMetadataWithSource(page, page.temporaryRoot, 'capacity.png');
    const requestsBefore = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length");

    await withHeldMetadataResponse(page, 'Busy then successful', { status: 429 }, async () => {
        await page.setInput('[data-testid=metadata-title]', 'Busy then successful');
        await waitForHeldMetadata(page);
        assert.equal(await page.evaluate('window.__scenarioHeldMetadata.syntheticStatus'), 429);
        assert.equal(
            await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length"),
            requestsBefore,
            'The held synthetic 429 does not reach the Flask preview endpoint.',
        );

        await releaseHeldMetadata(page);
        await page.until(() => page.evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'Busy then successful')"), 'successful Metadata retry after the held 429');
        await page.until(() => page.evaluate("document.querySelector('.preview-panel img')?.src.startsWith('blob:') && !document.body.innerText.includes('Updating live preview…')"), 'settled preview after the held 429 retry');
    });

    assert.equal(
        await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata' && request.payload?.settings?.photoName === 'Busy then successful').length"),
        1,
        'The busy response is followed by one successful server retry.',
    );
    assert.equal(await page.evaluate('window.fetch === window.__harnessRequestLoggerFetch'), true);
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    await assertNoScenarioJobs(page, initialJobs);
    console.log('Passed held-429 case: the scheduler retried once and completed the current preview.');
}

async function scenarioSelectionAndHistory(page) {
    await openHome(page);
    const initialJobs = await previewJobCount(page);
    assert.equal(await page.evaluate('window.toolkitRequests.length'), 0, 'A fresh home sends no processing requests.');
    assert.equal(await page.evaluate("document.querySelectorAll('[data-testid=dock-file-input]').length"), 0, 'A fresh home has no hidden sample workspace.');

    await page.click('[data-testid=tool-card-qrcode]');
    await page.until(() => page.evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-url]')"), 'QR navigation');
    await page.evaluate('history.back()');
    await page.until(() => page.evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-qrcode]')"), 'Back to home');
    await page.evaluate('history.forward()');
    await page.until(() => page.evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-generate]')"), 'Forward to QR');
    assert.equal(await page.evaluate('window.toolkitRequests.length'), 0, 'Browser history navigation sends no processing requests.');

    await page.click('[data-testid=brand-home]');
    await page.until(() => page.evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-metadata]')"), 'home from QR');
    await page.click('[data-testid=tool-card-metadata]');
    await page.until(() => page.evaluate("location.pathname === '/metadata' && !!document.querySelector('[data-testid=dock-file-input]')"), 'Metadata route');
    const fixtureRoot = path.join(page.temporaryRoot, 'fixtures');
    fs.mkdirSync(fixtureRoot, { recursive: true });
    const firstPath = path.join(fixtureRoot, 'first.png');
    const secondPath = path.join(fixtureRoot, 'second.png');
    fs.writeFileSync(firstPath, makeTinyPngFixture());
    fs.writeFileSync(secondPath, makeTinyPngFixture());
    await page.setFiles([firstPath, secondPath]);
    await page.until(() => page.evaluate("document.querySelector('[data-testid=metadata-title]')?.value === 'first' && !!document.querySelector('button[aria-label=\"Select second.png\"]')"), 'first source selected from a two-image intake');

    await page.click('button[title="Next image"]');
    await page.until(() => page.evaluate("document.querySelector('[data-testid=metadata-title]')?.value === 'second'"), 'second source selection');
    await page.setInput('[data-testid=metadata-title]', 'Second retained draft');
    await page.click('button[title="Previous image"]');
    await page.until(() => page.evaluate("document.querySelector('[data-testid=metadata-title]')?.value === 'first'"), 'return to first source selection');
    await page.click('button[title="Next image"]');
    await page.until(() => page.evaluate("document.querySelector('[data-testid=metadata-title]')?.value === 'Second retained draft'"), 'second source draft restored after selection');

    await page.evaluate('history.back()');
    await page.until(() => page.evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-metadata]')"), 'Back from Metadata to home');
    await page.evaluate('history.forward()');
    await page.until(() => page.evaluate("location.pathname === '/metadata' && document.querySelector('[data-testid=metadata-title]')?.value === 'Second retained draft'"), 'Forward restores Metadata selection and draft');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    await assertNoScenarioJobs(page, initialJobs);
    console.log('Passed clean selection/history case: image identity, second-image draft and route history survived.');
}

async function scenarioFetchFailureRestoration(page) {
    await openHome(page);
    const initialJobs = await previewJobCount(page);
    try {
        await assert.rejects(
            withHeldMetadataResponse(page, 'Failure restoration probe', {}, async () => {
                await page.evaluate(`(() => {
                    window.fetch = async () => { throw Error('temporary fetch patch'); };
                    window.setTimeout = () => 1;
                    window.clearTimeout = () => {};
                    window.setInterval = () => 1;
                    window.clearInterval = () => {};
                    window.requestAnimationFrame = () => 1;
                    window.cancelAnimationFrame = () => {};
                })()`);
                throw Error('intentional scenario failure probe');
            }),
            /intentional scenario failure probe/,
        );
    } finally {
        await restorePageInterceptors(page);
    }
    assert.deepEqual(await page.evaluate(`({
        fetch: window.fetch === window.__harnessNativeFetch,
        setTimeout: window.setTimeout === window.__harnessNativeTimers.setTimeout,
        clearTimeout: window.clearTimeout === window.__harnessNativeTimers.clearTimeout,
        setInterval: window.setInterval === window.__harnessNativeTimers.setInterval,
        clearInterval: window.clearInterval === window.__harnessNativeTimers.clearInterval,
        requestAnimationFrame: window.requestAnimationFrame === window.__harnessNativeTimers.requestAnimationFrame,
        cancelAnimationFrame: window.cancelAnimationFrame === window.__harnessNativeTimers.cancelAnimationFrame,
    })`), {
        fetch: true,
        setTimeout: true,
        clearTimeout: true,
        setInterval: true,
        clearInterval: true,
        requestAnimationFrame: true,
        cancelAnimationFrame: true,
    }, 'Fetch and timer patches restore after a failed scenario.');
    await assertNoScenarioJobs(page, initialJobs);
    console.log('Passed failure-path probe: fetch and timer interceptors restored after a rejected scenario callback.');
}

function makeTinyPngFixture() {
    return rgbPngFixture(17, 13, (x, y) => [x < 17 / 2 ? 240 : 20, y < 13 / 2 ? 40 : 180, 80]);
}

function makeHighColorPngFixture() {
    let state = 0x4f1bbcdc;
    const nextByte = () => {
        state ^= state << 13;
        state ^= state >>> 17;
        state ^= state << 5;
        state >>>= 0;
        return state & 0xff;
    };
    return rgbPngFixture(256, 256, () => [nextByte(), nextByte(), nextByte()]);
}

function rgbPngFixture(width, height, colorAt) {
    const zlib = require('node:zlib');
    const pixels = Buffer.alloc((width * 3 + 1) * height);
    for (let y = 0; y < height; y++) {
        const row = y * (width * 3 + 1);
        pixels[row] = 0;
        for (let x = 0; x < width; x++) {
            const [red, green, blue] = colorAt(x, y);
            pixels[row + 1 + x * 3] = red;
            pixels[row + 2 + x * 3] = green;
            pixels[row + 3 + x * 3] = blue;
        }
    }
    const crcTable = Array.from({ length: 256 }, (_, n) => {
        let c = n;
        for (let k = 0; k < 8; k++) c = (c & 1) ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
        return c >>> 0;
    });
    const crc32 = buffer => {
        let crc = 0xffffffff;
        for (const byte of buffer) crc = crcTable[(crc ^ byte) & 0xff] ^ (crc >>> 8);
        return (crc ^ 0xffffffff) >>> 0;
    };
    const chunk = (type, data) => {
        const typeData = Buffer.from(type);
        const length = Buffer.alloc(4); length.writeUInt32BE(data.length);
        const checksum = Buffer.alloc(4); checksum.writeUInt32BE(crc32(Buffer.concat([typeData, data])));
        return Buffer.concat([length, typeData, data, checksum]);
    };
    const ihdr = Buffer.alloc(13);
    ihdr.writeUInt32BE(width, 0); ihdr.writeUInt32BE(height, 4);
    ihdr[8] = 8; ihdr[9] = 2;
    return Buffer.concat([
        Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
        chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(pixels)), chunk('IEND', Buffer.alloc(0)),
    ]);
}

module.exports = {
    makeHighColorPngFixture,
    makeTinyPngFixture,
    openMetadataWithSource,
    openHome,
    uploadSource,
    withHeldMetadataResponse,
    scenarioCrossToolSerialization,
    scenarioFetchFailureRestoration,
    scenarioHeld429,
    scenarioLatestEdit,
    scenarioSelectionAndHistory,
};
