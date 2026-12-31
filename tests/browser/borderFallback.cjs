'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { openHome, restorePageInterceptors } = require('./harness.cjs');

const createTiffScript = String.raw`
from PIL import Image, ImageDraw
import sys

path, width, height, orientation = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
image = Image.new('RGB', (width, height), (85, 115, 145))
draw = ImageDraw.Draw(image)
block = 48
draw.rectangle((0, 0, block - 1, block - 1), fill=(220, 25, 35))
draw.rectangle((width - block, 0, width - 1, block - 1), fill=(20, 190, 40))
draw.rectangle((0, height - block, block - 1, height - 1), fill=(25, 50, 220))
draw.rectangle((width - block, height - block, width - 1, height - 1), fill=(230, 195, 20))
exif = Image.Exif()
exif[274] = orientation
image.save(path, format='TIFF', exif=exif)
`;

const comparePixelsScript = String.raw`
from PIL import Image, ImageOps
import sys

with Image.open(sys.argv[1]) as original:
    expected = ImageOps.exif_transpose(original).convert('RGB')
with Image.open(sys.argv[2]) as downloaded:
    actual = ImageOps.exif_transpose(downloaded).convert('RGB')
if actual.size != expected.size or actual.tobytes() != expected.tobytes():
    raise SystemExit('downloaded Border pixels differ from the oriented synthetic TIFF')
`;

function createSyntheticTiff(temporaryRoot, fileName, width = 2400, height = 1600, orientation = 1) {
    const filePath = path.join(temporaryRoot, fileName);
    const result = spawnSync(
        process.env.PYTHON || 'python',
        ['-c', createTiffScript, filePath, String(width), String(height), String(orientation)],
        { cwd: path.resolve(__dirname, '../..'), env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' },
    );
    assert.equal(result.status, 0, 'The synthetic TIFF fixture is created.');
    return filePath;
}

async function openBorder(page) {
    await openHome(page);
    await page.click('[data-testid=tool-card-border]');
    await page.until(
        () => page.evaluate("location.pathname === '/border' && !!document.querySelector('[data-testid=dock-file-input]')"),
        'Border workspace',
    );
}

async function selectSource(page, fileName) {
    const selector = `button[aria-label=${JSON.stringify(`Select ${fileName}`)}]`;
    await page.evaluate(`document.querySelector(${JSON.stringify(selector)})?.click()`);
    await page.until(
        () => page.evaluate(`${JSON.stringify(selector)} && document.querySelector(${JSON.stringify(selector)})?.parentElement?.className.includes('scale-105')`),
        'selected Border source',
    );
    await page.until(
        () => page.evaluate(`document.querySelector('.preview-panel img')?.alt.includes(${JSON.stringify(fileName)})`),
        'selected Border preview image',
    );
}

async function failLocalDecode(page, fileName) {
    const localState = await page.until(
        () => page.evaluate(`(() => {
            const image = document.querySelector('.preview-panel img');
            const imageUrl = image?.getAttribute('src') || '';
            if (imageUrl.startsWith('/api/preview-sources/')) return 'fallback-started';
            if (imageUrl.startsWith('blob:') && image?.complete) return image.naturalWidth > 0 ? 'native-decoded' : 'decode-failed';
            return null;
        })()`),
        `local ${fileName} decode state`,
    );
    if (localState === 'native-decoded') {
        await page.evaluate("document.querySelector('[data-testid=border-live-preview] img')?.dispatchEvent(new Event('error'))");
    }
}

async function waitForRegistration(page, fileName, count = 1) {
    return page.until(
        () => page.evaluate(`(() => {
            const requests = window.toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.form?.image?.name === ${JSON.stringify(fileName)} && request.done && request.response?.source_id);
            return requests.length >= ${count} ? requests.at(${count - 1}).response : null;
        })()`),
        'synthetic source registration',
    );
}

async function waitForDisplay(page, sourceId, width, height) {
    await page.until(
        () => page.evaluate(`(() => {
            const image = document.querySelector('[data-testid=border-live-preview] img');
            return !!image && image.complete && image.naturalWidth === ${width} && image.naturalHeight === ${height}
                && image.getAttribute('src')?.includes('/api/preview-sources/${encodeURIComponent(sourceId)}/display');
        })()`),
        'registered TIFF display image',
    );
}

async function registrationCount(page, fileName) {
    return page.evaluate(`window.toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.form?.image?.name === ${JSON.stringify(fileName)}).length`);
}

async function scenarioBorderFallbackNativeBounds(page) {
    const fileName = 'border-large.tiff';
    const sourcePath = createSyntheticTiff(page.temporaryRoot, fileName);
    await openBorder(page);
    await page.setFiles([sourcePath]);
    await page.until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(`button[aria-label="Select ${fileName}"]`)})`), 'large TIFF intake');
    await selectSource(page, fileName);
    await failLocalDecode(page, fileName);
    const registration = await waitForRegistration(page, fileName);
    assert.equal(registration.width, 2400, 'Registration reports native TIFF width.');
    assert.equal(registration.height, 1600, 'Registration reports native TIFF height.');
    await waitForDisplay(page, registration.source_id, 1200, 800);

    await page.setInput('select.field', 'Default');
    await page.setInput('input[type=range]', '0');
    await page.delay(200);
    assert.equal(
        await page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size')"),
        '2400x1600',
        'The local Border frame keeps native Default geometry at zero percent.',
    );

    const requestsBeforeLocalEdits = await page.evaluate('window.toolkitRequests.length');
    await page.setInput('input[type=range]', '17');
    await page.setInput('input[type=range]', '0');
    await page.delay(150);
    assert.equal(await page.evaluate('window.toolkitRequests.length'), requestsBeforeLocalEdits, 'Ordinary local Border edits do not register or upload the TIFF again.');
    assert.equal(await page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size')"), '2400x1600', 'The reduced display never becomes export geometry.');
    assert.equal(page.browserErrors.length, 0, 'The fallback has no browser exceptions.');
    console.log('Passed large TIFF Border fallback: native 2400×1600 geometry, 1200×800 display, Default ratio, zero percent, and request-free local edits.');
}

async function scenarioBorderFallbackRotatedDownload(page) {
    const fileName = 'border-rotated.tiff';
    const sourcePath = createSyntheticTiff(page.temporaryRoot, fileName, 2400, 1600, 6);
    await openBorder(page);
    await page.setFiles([sourcePath]);
    await page.until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(`button[aria-label="Select ${fileName}"]`)})`), 'rotated TIFF intake');
    await selectSource(page, fileName);
    await failLocalDecode(page, fileName);
    const registration = await waitForRegistration(page, fileName);
    assert.equal(registration.width, 1600, 'Rotated registration reports the oriented native width.');
    assert.equal(registration.height, 2400, 'Rotated registration reports the oriented native height.');
    await waitForDisplay(page, registration.source_id, 800, 1200);
    await page.setInput('select.field', 'Default');
    await page.setInput('input[type=range]', '0');
    await page.delay(200);
    assert.equal(
        await page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size')"),
        '1600x2400',
        'The rotated Border frame keeps native geometry at zero percent.',
    );

    await page.click('[data-testid=generate-selected]');
    const borderRequestEntry = await page.until(
        () => page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').at(-1)?.response ? window.toolkitRequests.filter(request => request.url === '/white-border').at(-1) : null"),
        'rotated TIFF Border export accepted',
    );
    assert.equal(borderRequestEntry.status, 202, 'The rotated TIFF export is accepted.');
    const submittedJob = borderRequestEntry.response;
    await page.until(
        () => page.evaluate(`(() => {
            const submission = window.toolkitRequests.filter(request => request.url === '/white-border').at(-1);
            return submission?.response?.status === 'succeeded'
                || window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/jobs/${submittedJob.id}`)} && request.response?.status === 'succeeded');
        })()`),
        'rotated TIFF Border export completion',
    );
    const job = await (await fetch(new URL(`/api/jobs/${encodeURIComponent(submittedJob.id)}`, page.origin))).json();
    assert.equal(job.outputs.length, 1, 'One rotated TIFF Border output is generated.');
    const output = job.outputs[0];
    const download = await fetch(new URL(`/download/${encodeURIComponent(job.id)}/${encodeURIComponent(output.output_filename)}`, page.origin));
    assert.equal(download.status, 200, 'The rotated TIFF output is downloadable.');
    const downloadedPath = path.join(page.temporaryRoot, 'border-output.tiff');
    fs.writeFileSync(downloadedPath, Buffer.from(await download.arrayBuffer()));
    const pixelCheck = spawnSync(
        process.env.PYTHON || 'python',
        ['-c', comparePixelsScript, sourcePath, downloadedPath],
        { cwd: path.resolve(__dirname, '../..'), env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' },
    );
    assert.equal(pixelCheck.status, 0, 'Downloaded TIFF pixels equal the independently oriented native source at zero percent.');
    assert.equal(page.browserErrors.length, 0, 'The rotated fallback and export have no browser exceptions.');
    console.log('Passed rotated TIFF Border fallback and export: oriented native bounds, half-size display, and exact downloaded pixels.');
}

async function holdRegistration(page, fileName) {
    await page.evaluate(`(() => {
        const state = { fileName: ${JSON.stringify(fileName)}, ready: false, release: null };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            const image = init.body instanceof FormData ? init.body.get('image') : null;
            if (url === '/api/preview-sources' && image?.name === state.fileName && !state.ready) {
                const response = await previousFetch(input, init);
                state.sourceId = await response.clone().json().then(body => body.source_id);
                state.ready = true;
                await new Promise(resolve => { state.release = resolve; });
                return response;
            }
            return previousFetch(input, init);
        };
        window.__borderRegistrationHold = state;
    })()`);
}

async function releaseRegistration(page) {
    await page.evaluate('window.__borderRegistrationHold?.release?.()');
}

async function runBorderFallbackIdentityAndRemoval(page) {
    const firstName = 'border-late.tiff';
    const secondName = 'border-local.png';
    const removedName = 'border-removed.tiff';
    const firstPath = createSyntheticTiff(page.temporaryRoot, firstName, 240, 160);
    const removedPath = createSyntheticTiff(page.temporaryRoot, removedName, 240, 160);
    const secondPath = path.join(page.temporaryRoot, secondName);
    const pngResult = spawnSync(
        process.env.PYTHON || 'python',
        ['-c', 'from PIL import Image; import sys; Image.new("RGB", (80, 60), (40, 110, 180)).save(sys.argv[1], format="PNG")', secondPath],
        { cwd: path.resolve(__dirname, '../..'), env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' },
    );
    assert.equal(pngResult.status, 0, 'The synthetic local PNG fixture is created.');

    await openBorder(page);
    await page.setInput('select.field', 'Default');
    await page.setInput('input[type=range]', '0');
    await holdRegistration(page, firstName);
    await page.setFiles([firstPath, secondPath, removedPath]);
    await page.until(
        () => page.evaluate("document.querySelectorAll('button[aria-label^=\"Select border-\"]').length === 3"),
        'three synthetic Border sources',
    );
    await selectSource(page, firstName);
    await failLocalDecode(page, firstName);
    await page.until(() => page.evaluate('window.__borderRegistrationHold?.ready === true'), 'delayed first registration response');

    await page.click('button[title="Next image"]');
    await page.until(
        () => page.evaluate(`document.querySelector('[data-testid=border-live-preview] img')?.alt.includes(${JSON.stringify(secondName)})`),
        'next source selected during delayed fallback',
    );
    await releaseRegistration(page);
    const firstRegistration = await waitForRegistration(page, firstName);
    await page.delay(150);
    assert.equal(await page.evaluate("document.querySelector('[data-testid=border-live-preview] img')?.alt"), `${secondName} with a white border`, 'The late TIFF registration does not replace the selected PNG preview.');
    assert.equal(await page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size')"), '80x60', 'The late TIFF response does not overwrite another source geometry.');

    await page.click('button[title="Previous image"]');
    await page.until(
        () => page.evaluate(`document.querySelector('[data-testid=border-live-preview] img')?.alt.includes(${JSON.stringify(firstName)})`),
        'previous source selected after delayed registration',
    );
    await failLocalDecode(page, firstName);
    await waitForDisplay(page, firstRegistration.source_id, 240, 160);
    await page.click('button[title="Next image"]');
    await page.until(
        () => page.evaluate(`document.querySelector('[data-testid=border-live-preview] img')?.alt.includes(${JSON.stringify(secondName)})`),
        'next source selected after fallback recovery',
    );

    await holdRegistration(page, removedName);
    await selectSource(page, removedName);
    await failLocalDecode(page, removedName);
    await page.until(() => page.evaluate('window.__borderRegistrationHold?.ready === true'), 'registration response before source removal');
    await page.evaluate(`document.querySelector(${JSON.stringify(`button[aria-label="Remove ${removedName}"]`)})?.click()`);
    await page.until(
        () => page.evaluate(`!Array.from(document.querySelectorAll('button[aria-label]')).some(button => button.getAttribute('aria-label') === ${JSON.stringify(`Select ${removedName}`)})`),
        'remove the source with a pending registration',
    );
    const pendingSourceId = await page.evaluate('window.__borderRegistrationHold.sourceId');
    await releaseRegistration(page);
    await page.until(
        () => page.evaluate(`window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/preview-sources/${pendingSourceId}`)} && request.status === 204)`),
        'release late registration after source removal',
    );
    assert.equal(await page.evaluate(`Array.from(document.querySelectorAll('[data-testid=border-live-preview] img')).some(image => image.alt.includes(${JSON.stringify(removedName)}))`), false, 'The delayed registration cannot restore a removed source.');
    assert.equal(page.browserErrors.length, 0, 'Selection and removal races have no browser exceptions.');
    console.log('Passed Border fallback identity checks: next/previous selection, late response after selection change, and release after source removal.');
}

async function scenarioBorderFallbackIdentityAndRemoval(page) {
    let primaryError = null;
    try {
        await runBorderFallbackIdentityAndRemoval(page);
    } catch (error) {
        primaryError = error;
    }

    const cleanupErrors = [];
    try {
        await page.evaluate('window.__borderRegistrationHold?.release?.()');
    } catch (error) {
        cleanupErrors.push(error);
    }
    try {
        await restorePageInterceptors(page);
    } catch (error) {
        cleanupErrors.push(error);
    }

    if (primaryError && cleanupErrors.length)
        throw new AggregateError([primaryError, ...cleanupErrors], 'Border fallback scenario and interceptor cleanup failed.');
    if (primaryError) throw primaryError;
    if (cleanupErrors.length)
        throw new AggregateError(cleanupErrors, 'Border fallback interceptor cleanup failed.');
}

async function deleteDisplaySource(page, sourceId) {
    const status = await page.evaluate(`fetch(${JSON.stringify(`/api/preview-sources/${sourceId}`)}, { method: 'DELETE' }).then(response => response.status)`);
    assert.equal(status, 204, 'The synthetic display handle is expired.');
}

async function scenarioBorderFallbackExpiredHandle(page) {
    const fileName = 'border-expired.tiff';
    const rateLimitedName = 'border-rate-limited.tiff';
    const sourcePath = createSyntheticTiff(page.temporaryRoot, fileName, 240, 160);
    const rateLimitedPath = createSyntheticTiff(page.temporaryRoot, rateLimitedName, 240, 160);
    await openBorder(page);
    await page.setFiles([sourcePath, rateLimitedPath]);
    await page.until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(`button[aria-label="Select ${fileName}"]`)})`), 'expiry TIFF intake');
    await selectSource(page, fileName);
    await failLocalDecode(page, fileName);
    const firstRegistration = await waitForRegistration(page, fileName, 1);
    await waitForDisplay(page, firstRegistration.source_id, 240, 160);

    await deleteDisplaySource(page, firstRegistration.source_id);
    await page.evaluate(`(() => {
        const image = document.querySelector('[data-testid=border-live-preview] img');
        image.src = image.src + '?expired-display-reload';
    })()`);
    const replacement = await waitForRegistration(page, fileName, 2);
    assert.notEqual(replacement.source_id, firstRegistration.source_id, 'An expired display is replaced by a new registration handle.');
    await waitForDisplay(page, replacement.source_id, 240, 160);
    assert.equal(await registrationCount(page, fileName), 2, 'One expired handle causes exactly one forced replacement.');

    await deleteDisplaySource(page, replacement.source_id);
    await page.evaluate(`(() => {
        const image = document.querySelector('[data-testid=border-live-preview] img');
        image.src = image.src + '?persistent-display-reload';
    })()`);
    await page.until(
        () => page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.innerText.includes('cannot be previewed')"),
        'persistent display failure message',
    );
    assert.equal(await registrationCount(page, fileName), 2, 'Persistent display failure stops without a registration loop.');

    await selectSource(page, rateLimitedName);
    await failLocalDecode(page, rateLimitedName);
    const rateLimitedRegistration = await waitForRegistration(page, rateLimitedName);
    await waitForDisplay(page, rateLimitedRegistration.source_id, 240, 160);
    await deleteDisplaySource(page, rateLimitedRegistration.source_id);
    await page.evaluate(`(() => {
        const state = { fileName: ${JSON.stringify(rateLimitedName)}, attempts: 0 };
        const previousFetch = window.fetch;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            const image = init.body instanceof FormData ? init.body.get('image') : null;
            if (url === '/api/preview-sources' && image?.name === state.fileName) {
                state.attempts += 1;
                return new Response(JSON.stringify({ error: 'Synthetic rate limit.' }), {
                    status: 429,
                    headers: { 'Content-Type': 'application/json' },
                });
            }
            return previousFetch(input, init);
        };
        window.__borderRateLimitedRegistration = state;
    })()`);
    await page.evaluate(`(() => {
        const image = document.querySelector('[data-testid=border-live-preview] img');
        image.src = image.src + '?forced-registration-rate-limit';
    })()`);
    await page.until(
        () => page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.innerText.includes('cannot be previewed')"),
        'bounded error after the forced registration is rate limited',
    );
    assert.equal(await page.evaluate('window.__borderRateLimitedRegistration.attempts'), 1, 'A forced registration 429 is attempted once.');
    await page.delay(1100);
    assert.equal(await page.evaluate('window.__borderRateLimitedRegistration.attempts'), 1, 'A forced registration 429 does not enter the queue retry loop.');
    assert.equal(await registrationCount(page, rateLimitedName), 1, 'The rejected forced refresh creates no additional source handle.');
    await restorePageInterceptors(page);
    assert.equal(page.browserErrors.length, 0, 'Expired and persistent display failures have no browser exceptions.');
    console.log('Passed expired Border display recovery: one forced replacement, bounded persistent failure, and one rejected forced registration attempt.');
}

async function installWarmPaletteHold(page) {
    await page.evaluate(`(() => {
        const state = {
            held: false,
            released: false,
            release: null,
            displayRequests: 0,
            initialSourceId: null,
            replacementSourceId: null,
            replacementStatus: null,
        };
        const previousFetch = window.fetch;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url === '/api/previews/palette') {
                const payload = JSON.parse(init.body);
                state.initialSourceId ||= payload.source_id;
                const response = await previousFetch(input, init);
                if (payload.source_id !== state.initialSourceId && !state.held) {
                    state.replacementSourceId = payload.source_id;
                    state.replacementStatus = response.status;
                    state.held = true;
                    await new Promise(resolve => { state.release = resolve; });
                    state.released = true;
                }
                return response;
            }
            return previousFetch(input, init);
        };
        state.observer = new PerformanceObserver(entries => {
            for (const entry of entries.getEntries()) {
                if (entry.name.includes('/api/preview-sources/') && entry.name.includes('/display'))
                    state.displayRequests += 1;
            }
        });
        state.observer.observe({ entryTypes: ['resource'] });
        window.__borderWarmPalette = state;
    })()`);
}

async function runBorderFallbackAfterWarmPalette(page) {
    const fileName = 'border-warm.tiff';
    const sourcePath = createSyntheticTiff(page.temporaryRoot, fileName, 2100, 1400);
    await openHome(page);
    await installWarmPaletteHold(page);
    await page.click('[data-testid=tool-card-palette]');
    await page.until(
        () => page.evaluate("location.pathname === '/palette' && !!document.querySelector('[data-testid=dock-file-input]')"),
        'Palette workspace for warm Border fallback',
    );
    await page.setFiles([sourcePath]);
    await page.until(
        () => page.evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/palette' && request.status === 200) && !!document.querySelector('[data-testid=palette-live-preview]') && !document.body.innerText.includes('Updating palette preview')"),
        'settled initial Palette preview',
    );
    const initialSourceId = await page.evaluate('window.__borderWarmPalette.initialSourceId');
    await deleteDisplaySource(page, initialSourceId);
    await page.setInput('input[type=range]', '8');
    await page.until(
        () => page.evaluate('window.__borderWarmPalette?.held === true'),
        'held Palette computation on the replacement handle',
    );
    const paletteState = await page.evaluate(`(() => {
        const requests = window.toolkitRequests.filter(request => request.url === '/api/previews/palette');
        return {
            initialSourceId: window.__borderWarmPalette.initialSourceId,
            replacementSourceId: window.__borderWarmPalette.replacementSourceId,
            replacementStatus: window.__borderWarmPalette.replacementStatus,
            initialStatuses: requests.filter(request => request.payload?.source_id === window.__borderWarmPalette.initialSourceId).map(request => request.status),
        };
    })()`);
    assert(paletteState.initialStatuses.includes(200), 'Palette completed its original request before handle expiry.');
    assert(paletteState.initialStatuses.includes(404), 'Palette observes the expired original handle after the count change.');
    assert.equal(paletteState.replacementStatus, 200, 'Palette replacement computation is live and held.');
    assert(paletteState.replacementSourceId, 'Palette registered one replacement source before the held response.');
    assert.notEqual(paletteState.replacementSourceId, paletteState.initialSourceId, 'The held Palette response uses a replacement source.');
    assert.equal(await registrationCount(page, fileName), 2, 'Palette made the initial registration and one replacement.');

    await page.click('[data-testid=nav-border]');
    await page.until(
        () => page.evaluate(`location.pathname === '/border' && document.querySelector('.preview-panel img')?.alt.includes(${JSON.stringify(fileName)})`),
        'Border workspace while Palette remains active',
    );
    await page.setInput('select.field', 'Default');
    await page.setInput('input[type=range]', '0');
    await failLocalDecode(page, fileName);

    const heldView = await page.evaluate(`(() => {
        const image = document.querySelector('.preview-panel img');
        return {
            stillHeld: window.__borderWarmPalette.held && !window.__borderWarmPalette.released,
            source: image?.getAttribute('src') || '',
            displayRequests: window.__borderWarmPalette.displayRequests,
        };
    })()`);
    assert.equal(heldView.stillHeld, true, 'The Palette browser response is still held.');
    assert(heldView.source.startsWith('blob:'), 'Border keeps the local original visible while Palette is active.');
    assert.equal(heldView.displayRequests, 0, 'Border makes no display request while the Palette browser response is held.');

    await page.evaluate('window.__borderWarmPalette.release?.()');
    await waitForDisplay(page, paletteState.replacementSourceId, 1200, 800);
    assert.equal(await page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size')"), '2100x1400', 'The warm Palette source keeps native Border geometry.');
    assert.equal(await registrationCount(page, fileName), 2, 'Waiting for Palette does not register the source a third time.');

    await page.click('[data-testid=generate-selected]');
    const borderRequest = await page.until(
        () => page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').at(-1)?.response ? window.toolkitRequests.filter(request => request.url === '/white-border').at(-1) : null"),
        'Border export accepted after the Palette preview settles',
    );
    assert.equal(borderRequest.status, 202, 'The warm Border export is accepted.');
    const submittedJob = borderRequest.response;
    const payload = JSON.parse(borderRequest.form.payload);
    assert.equal(borderRequest.form.images, undefined, 'Border export does not upload a third original.');
    assert.deepEqual(payload.sourceIds, [paletteState.replacementSourceId], 'Border export reuses Palette’s replacement registration.');
    await page.until(
        () => page.evaluate(`window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/jobs/${submittedJob.id}`)} && request.response?.status === 'succeeded')`),
        'warm Border export completion',
    );
    assert.equal(await registrationCount(page, fileName), 2, 'The completed export still uses exactly two source registrations.');
    assert.equal(page.browserErrors.length, 0, 'Warm Palette-to-Border fallback has no browser exceptions.');
    console.log('Passed warm Palette-to-Border fallback: no display during the held Palette browser response, two registrations, native geometry, and export reuse.');
}

async function scenarioBorderFallbackAfterWarmPalette(page) {
    let primaryError = null;
    try {
        await runBorderFallbackAfterWarmPalette(page);
    } catch (error) {
        primaryError = error;
    }

    const cleanupErrors = [];
    try {
        await page.evaluate(`(() => {
            const state = window.__borderWarmPalette;
            state?.release?.();
            state?.observer?.disconnect();
        })()`);
    } catch (error) {
        cleanupErrors.push(error);
    }
    try {
        await restorePageInterceptors(page);
    } catch (error) {
        cleanupErrors.push(error);
    }

    if (primaryError && cleanupErrors.length)
        throw new AggregateError([primaryError, ...cleanupErrors], 'Warm Border scenario and interceptor cleanup failed.');
    if (primaryError) throw primaryError;
    if (cleanupErrors.length)
        throw new AggregateError(cleanupErrors, 'Warm Border interceptor cleanup failed.');
}

module.exports = {
    scenarioBorderFallbackAfterWarmPalette,
    scenarioBorderFallbackExpiredHandle,
    scenarioBorderFallbackIdentityAndRemoval,
    scenarioBorderFallbackNativeBounds,
    scenarioBorderFallbackRotatedDownload,
};
