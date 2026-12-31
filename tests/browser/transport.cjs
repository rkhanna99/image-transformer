'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { restorePageInterceptors, openHome } = require('./harness.cjs');

const projectRoot = path.resolve(__dirname, '../..');

function typeScriptDataUrl(filePath) {
    const ts = require(path.join(projectRoot, 'frontend/node_modules/typescript'));
    const source = fs.readFileSync(filePath, 'utf8');
    const result = ts.transpileModule(source, {
        compilerOptions: {
            module: ts.ModuleKind.ESNext,
            target: ts.ScriptTarget.ES2022,
        },
        fileName: filePath,
    });
    return 'data:text/javascript;base64,' + Buffer.from(result.outputText).toString('base64');
}

async function loadToolkitApi() {
    const apiPath = path.join(projectRoot, 'frontend/src/lib/toolkitApi.ts');
    let source = fs.readFileSync(apiPath, 'utf8');
    const responsePath = path.join(projectRoot, 'frontend/src/lib/apiResponses.ts');
    if (fs.existsSync(responsePath)) {
        const responseUrl = typeScriptDataUrl(responsePath);
        source = source.replace(/from\s+(['"])\.\/apiResponses\1/g, `from '${responseUrl}'`);
    }
    const ts = require(path.join(projectRoot, 'frontend/node_modules/typescript'));
    const result = ts.transpileModule(source, {
        compilerOptions: {
            module: ts.ModuleKind.ESNext,
            target: ts.ScriptTarget.ES2022,
        },
        fileName: apiPath,
    });
    const dataUrl = 'data:text/javascript;base64,' + Buffer.from(result.outputText).toString('base64');
    return import(dataUrl);
}

function jsonResponse(value, status = 200) {
    return new Response(JSON.stringify(value), {
        status,
        headers: { 'Content-Type': 'application/json' },
    });
}

function textResponse(value, status = 200, contentType = 'text/html') {
    return new Response(value, { status, headers: { 'Content-Type': contentType } });
}

async function withFetch(handler, action) {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = handler;
    try {
        return await action();
    } finally {
        globalThis.fetch = originalFetch;
    }
}

const validRegistration = {
    source_id: 'source-synthetic',
    width: 12,
    height: 8,
};

function makeJob({ status = 'queued', outputs = [], totalItems = outputs.length || 1, id = 'job-synthetic' } = {}) {
    return {
        id,
        type: 'metadata',
        source: 'metadata',
        status,
        total_items: totalItems,
        created_at: '2026-12-28T00:00:00+00:00',
        updated_at: '2026-12-28T00:00:01+00:00',
        outputs,
        error: status === 'failed' ? 'Unable to process this image.' : null,
        preview_urls: outputs.map((_output, index) => `/static/uploads/jobs/${id}/preview-${index}.jpg`),
        image_urls: outputs.map((_output, index) => `/static/uploads/jobs/${id}/image-${index}.jpg`),
        download_filenames: outputs.map(output => output.output_filename),
        results_page_url: `/results/${id}`,
        status_url: `/api/jobs/${id}`,
    };
}

const mixedOutputs = [
    {
        input_filename: 'first.png',
        output_filename: 'first-card.jpg',
        client_image_id: null,
        photo_title: null,
        metadata_options: { overlayStyle: 'card' },
    },
    {
        input_filename: 'second.png',
        output_filename: 'second-film.jpg',
        preview_filename: 'second-preview.jpg',
        client_image_id: 'source-two',
        metadata_options: { overlayStyle: 'film' },
    },
];

const validQr = {
    image_data_url: 'data:image/png;base64,AQIDBA==',
    mime_type: 'image/png',
    filename: 'qr-code.png',
    width: 128,
    height: 128,
    url: 'https://example.test/page',
    foreground: '#000000',
    background: '#FFFFFF',
    palette: [],
    color_source: 'fallback',
    notice: null,
    transparent_background: false,
    contrast_ratio: 21,
    warning: null,
};

async function verifyMalformedSuccesses(api) {
    const file = new File([new Uint8Array([1, 2, 3])], 'synthetic.png', { type: 'image/png' });

    await withFetch(async () => textResponse('<html>proxy response</html>'), async () => {
        await assert.rejects(
            api.registerPreviewSource(file),
            /unexpected response/i,
            'A successful HTML registration response is rejected.',
        );
    });

    await withFetch(async () => textResponse('not valid JSON', 200, 'application/json'), async () => {
        await assert.rejects(
            api.getJob('synthetic'),
            /unexpected response/i,
            'A successful invalid JSON job response is rejected.',
        );
    });

    await withFetch(async () => jsonResponse({ latitude: 91, longitude: 0 }), async () => {
        await assert.rejects(
            api.resolveAddress('synthetic address'),
            /unexpected response/i,
            'Out-of-range location coordinates are rejected.',
        );
    });

    await withFetch(async () => jsonResponse({
        source_id: 'source-synthetic',
        count: 7,
        palette: [{ hex: '#123', frequency: 1 }],
    }), async () => {
        await assert.rejects(
            api.requestPalettePreview('source-synthetic', 7),
            /unexpected response/i,
            'Malformed palette swatches are rejected.',
        );
    });

    await withFetch(async () => jsonResponse({ ...validQr, image_data_url: '<svg>not an image</svg>' }), async () => {
        await assert.rejects(
            api.requestQrCode(new FormData()),
            /unexpected response/i,
            'A QR response without encoded image bytes is rejected.',
        );
    });

    const missingUrls = makeJob({ status: 'succeeded', outputs: mixedOutputs, totalItems: 2 });
    delete missingUrls.image_urls;
    await withFetch(async () => jsonResponse(missingUrls), async () => {
        await assert.rejects(
            api.getJob('synthetic'),
            /unexpected response/i,
            'A completed job missing artifact URLs is rejected before rendering.',
        );
    });

    const wrongStatusOutputs = makeJob({
        status: 'queued',
        totalItems: 1,
        outputs: [{ output_filename: 'too-early.jpg' }],
    });
    await withFetch(async () => jsonResponse(wrongStatusOutputs), async () => {
        await assert.rejects(
            api.getJob('synthetic'),
            /unexpected response/i,
            'Queued jobs cannot publish output artifacts.',
        );
    });
}

async function verifyJobStatusesAndHistory(api) {
    const queued = makeJob({ status: 'queued', totalItems: 2, outputs: [] });
    const running = makeJob({ status: 'running', totalItems: 2, outputs: [] });
    const succeeded = makeJob({ status: 'succeeded', totalItems: 2, outputs: mixedOutputs });
    const failed = makeJob({ status: 'failed', totalItems: 1, outputs: [] });
    const replies = [queued, running, succeeded, failed];

    await withFetch(async () => jsonResponse(replies.shift()), async () => {
        assert.equal((await api.getJob('synthetic')).outputs.length, 0, 'Queued jobs have no output arrays.');
        assert.equal((await api.refreshJob('/api/jobs/synthetic')).outputs.length, 0, 'Running jobs have no output arrays.');
        const completed = await api.getJob('synthetic');
        assert.equal(completed.outputs.length, 2, 'A mixed completed batch retains both outputs in order.');
        assert.equal(completed.outputs[0].preview_filename, undefined, 'The legacy preview filename remains optional.');
        assert.equal(completed.outputs[0].client_image_id, null, 'A nullable historical client ID is accepted.');
        assert.equal(completed.outputs[0].photo_title, null, 'A nullable historical title is accepted.');
        assert.equal((await api.getJob('synthetic')).status, 'failed', 'Failed jobs remain readable.');
    });

    await withFetch(async () => jsonResponse(makeJob({
        status: 'succeeded',
        totalItems: 1,
        outputs: [{ output_filename: 'legacy-result.jpg' }],
    })), async () => {
        const legacy = await api.getJob('synthetic');
        assert.equal(legacy.preview_urls.length, 1, 'A saved legacy job with no preview filename remains readable.');
    });

    await withFetch(async () => jsonResponse({
        ...makeJob({ status: 'succeeded', totalItems: 1, outputs: [{ output_filename: 'unsafe.jpg' }] }),
        results_page_url: 'https://outside.invalid/results',
    }), async () => {
        await assert.rejects(api.getJob('synthetic'), /unexpected response/i, 'External saved-result links are rejected.');
    });

    await withFetch(async () => jsonResponse(makeJob({
        status: 'succeeded',
        totalItems: 2,
        outputs: [{ output_filename: 'one.jpg' }],
    })), async () => {
        await assert.rejects(api.getJob('synthetic'), /unexpected response/i, 'Completed output count must match the submitted batch.');
    });
}

async function verifyRegistrationAndPreviewReaders(api) {
    await withFetch(async () => jsonResponse({ latitude: 40.125, longitude: -73.875 }), async () => {
        const location = await api.resolveAddress('synthetic address');
        assert.deepEqual(location, { latitude: 40.125, longitude: -73.875 }, 'Valid location coordinates are retained.');
    });

    await withFetch(async () => jsonResponse({
        source_id: 'source-synthetic',
        count: 2,
        palette: [
            { hex: '#102030', frequency: 0.75 },
            { hex: '#ABCDEF', frequency: 0.25 },
        ],
    }), async () => {
        const preview = await api.requestPalettePreview('source-synthetic', 2);
        assert.deepEqual(preview.palette.map(swatch => swatch.hex), ['#102030', '#ABCDEF'], 'Valid ordered swatches are retained.');
    });
}

async function verifyQrColorSources(api) {
    for (const colorSource of ['default', 'manual', 'palette', 'fallback']) {
        await withFetch(async () => jsonResponse({ ...validQr, color_source: colorSource }), async () => {
            const result = await api.requestQrCode(new FormData());
            assert.equal(result.color_source, colorSource, `The ${colorSource} QR color source is accepted.`);
        });
    }
}

async function verifyBinaryAndStatusErrors(api) {
    await withFetch(async () => textResponse('<html>not a preview</html>', 200, 'text/plain'), async () => {
        await assert.rejects(
            api.requestMetadataPreview('source-synthetic', 1, {}),
            /unexpected response/i,
            'Metadata previews reject non-JPEG success responses.',
        );
    });

    await withFetch(async () => new Response(new Uint8Array(0), {
        status: 200,
        headers: { 'Content-Type': 'image/jpeg' },
    }), async () => {
        await assert.rejects(
            api.requestMetadataPreview('source-synthetic', 1, {}),
            /unexpected response/i,
            'Metadata previews reject empty JPEG bodies.',
        );
    });

    const imageBytes = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]);
    await withFetch(async () => new Response(imageBytes, {
        status: 200,
        headers: { 'Content-Type': 'image/jpeg' },
    }), async () => {
        const blob = await api.requestMetadataPreview('source-synthetic', 1, {});
        assert.equal(blob.type, 'image/jpeg', 'A nonempty JPEG preview keeps its MIME type.');
        assert.equal(blob.size, imageBytes.length, 'The original JPEG response bytes are retained.');
    });

    for (const [status, call] of [
        [404, () => api.getJob('synthetic')],
        [429, () => api.requestPalettePreview('source-synthetic', 7)],
    ]) {
        await withFetch(async () => textResponse('<html>status failure</html>', status), async () => {
            await assert.rejects(call(), error => {
                assert.equal(error.name, 'ApiRequestError', 'HTTP failures retain their typed error.');
                assert.equal(api.isApiRequestError(error), true, 'The exported status guard recognizes API failures.');
                assert.equal(error.status, status, `A non-JSON ${status} response keeps its status.`);
                assert.equal(error.message, `Request failed (${status})`, 'Non-JSON failures use a stable fallback message.');
                return true;
            });
        });
    }
}

async function verifyBodyReadAbort(api, status) {
    const originalFetch = globalThis.fetch;
    const controller = new AbortController();
    let requestSignal = null;
    let bodyStarted = false;
    globalThis.fetch = async (_input, init = {}) => {
        requestSignal = init.signal || null;
        return {
            ok: status >= 200 && status < 300,
            status,
            json: () => new Promise((_resolve, reject) => {
                bodyStarted = true;
                requestSignal.addEventListener('abort', () => reject(requestSignal.reason), { once: true });
            }),
        };
    };
    try {
        const outcome = api.refreshJob('/api/jobs/synthetic', controller.signal).then(
            () => null,
            error => error,
        );
        for (let index = 0; index < 12; index++) await Promise.resolve();
        assert.equal(bodyStarted, true, `The ${status} response body read started before abort.`);
        controller.abort();
        const error = await outcome;
        assert.equal(error?.name, 'AbortError', `A ${status} body-read abort remains an abort.`);
        assert.equal(api.isApiRequestError(error), false, `A ${status} body-read abort is not relabeled as an HTTP error.`);
    } finally {
        globalThis.fetch = originalFetch;
    }
}

async function verifyQrBytesAndMultipartBoundary(api) {
    await withFetch(async () => jsonResponse(validQr), async () => {
        const result = await api.requestQrCode(new FormData());
        assert.equal(result.image_data_url, validQr.image_data_url, 'QR data URL bytes are preserved without rewriting.');
        assert.deepEqual(Buffer.from(result.image_data_url.split(',')[1], 'base64'), Buffer.from([1, 2, 3, 4]));
    });

    const largeQr = {
        ...validQr,
        image_data_url: `data:image/png;base64,${'A'.repeat(1_000_000)}`,
    };
    await withFetch(async () => jsonResponse(largeQr), async () => {
        const result = await api.requestQrCode(new FormData());
        assert.equal(result.image_data_url.length, largeQr.image_data_url.length, 'A large valid QR payload is validated without altering its bytes.');
    });

    const file = new File([new Uint8Array([1, 2, 3])], 'synthetic.png', { type: 'image/png' });
    const calls = [
        ['registration', () => api.registerPreviewSource(file), validRegistration],
        ['single metadata submission', () => api.submitMetadataImage(file, {}), makeJob({ status: 'queued', totalItems: 1, outputs: [] })],
        ['batch metadata submission', () => api.submitMetadataBatch([file], { images: [] }), makeJob({ status: 'queued', totalItems: 1, outputs: [] })],
        ['border submission', () => api.submitBorderBatch([file], {}), makeJob({ status: 'queued', totalItems: 1, outputs: [] })],
        ['palette submission', () => api.submitPalette(file, 7, 'synthetic'), makeJob({ status: 'succeeded', totalItems: 1, outputs: mixedOutputs.slice(0, 1) })],
        ['QR submission', () => api.requestQrCode(new FormData()), validQr],
    ];

    for (const [label, call, body] of calls) {
        let requestInit = null;
        await withFetch(async (_input, init = {}) => {
            requestInit = init;
            return jsonResponse(body);
        }, async () => {
            await call();
        });
        assert(requestInit?.body instanceof FormData, `${label} keeps the browser FormData body.`);
        const headers = requestInit.headers || {};
        assert.equal(
            Object.keys(headers).some(name => name.toLowerCase() === 'content-type'),
            false,
            `${label} leaves the multipart boundary to the browser.`,
        );
    }
}

async function runFocusedChecks() {
    const api = await loadToolkitApi();
    await verifyMalformedSuccesses(api);
    await verifyJobStatusesAndHistory(api);
    await verifyRegistrationAndPreviewReaders(api);
    await verifyQrColorSources(api);
    await verifyBinaryAndStatusErrors(api);
    await verifyBodyReadAbort(api, 200);
    await verifyBodyReadAbort(api, 404);
    await verifyQrBytesAndMultipartBoundary(api);
}

async function scenarioTransport(page) {
    await runFocusedChecks();
    await openHome(page);
    try {
        await page.evaluate(`(() => {
            const originalFetch = window.fetch;
            window.__transportMalformedCount = 0;
            window.fetch = async (input, init = {}) => {
                const requestUrl = typeof input === 'string' ? input : input.url;
                if (requestUrl !== '/api/jobs/fixture') return originalFetch(input, init);
                window.__transportMalformedCount++;
                return new Response(JSON.stringify({
                    id: 'fixture',
                    type: 'metadata',
                    source: 'metadata',
                    status: 'succeeded',
                    total_items: 1,
                    created_at: '2026-12-28T00:00:00+00:00',
                    updated_at: '2026-12-28T00:00:01+00:00',
                    outputs: [{ output_filename: 'synthetic-result.jpg' }],
                    error: null,
                    preview_urls: ['/static/uploads/jobs/fixture/synthetic-preview.jpg'],
                    image_urls: [],
                    download_filenames: ['synthetic-result.jpg'],
                    results_page_url: '/results/fixture',
                    status_url: '/api/jobs/fixture',
                }), { status: 200, headers: { 'Content-Type': 'application/json' } });
            };
            history.pushState({}, '', '/results/fixture');
            window.dispatchEvent(new PopStateEvent('popstate'));
        })()`);
        await page.until(() => page.evaluate("location.pathname === '/results/fixture' && document.body.innerText.includes('Unable to load this saved job.') && document.body.innerText.includes('unexpected response')"), 'controlled malformed saved-job response message');
        assert.equal(await page.evaluate('window.__transportMalformedCount'), 1, 'The saved-results UI received one malformed 2xx response.');
        assert.equal(await page.evaluate("!!document.querySelector('.preview-panel img')"), false, 'Malformed artifact arrays do not publish a saved preview.');
        assert.equal(await page.evaluate("[...document.querySelectorAll('button')].some(button => button.textContent.includes('Download'))"), false, 'Malformed artifact arrays do not expose a download action.');
        assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
        console.log('Passed transport browser case: a malformed successful saved-job response showed a controlled message and published no artifact.');
    } finally {
        await restorePageInterceptors(page);
    }
}

if (require.main === module) {
    runFocusedChecks().then(() => {
        console.log('Passed transport checks: malformed JSON and endpoint shapes, status-specific job outputs, legacy records, safe URLs, JPEG bytes, typed errors, QR identity, and multipart boundaries.');
    }).catch(error => {
        console.error(error.stack || error);
        process.exitCode = 1;
    });
}

module.exports = { loadToolkitApi, runFocusedChecks, scenarioTransport };
