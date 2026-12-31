'use strict';

// Privacy disclosures and the request paths they describe. Fixtures are
// synthetic and the address provider is replaced by a local fetch stub.
const assert = require('node:assert/strict');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { openHome } = require('./harness.cjs');
const { makeTinyPngFixture } = require('./workspace.cjs');

async function requestCount(page) {
    return page.evaluate('window.toolkitRequests.length');
}

async function clickEnter(page) {
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyDown',
        key: 'Enter',
        code: 'Enter',
        windowsVirtualKeyCode: 13,
    });
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyUp',
        key: 'Enter',
        code: 'Enter',
        windowsVirtualKeyCode: 13,
    });
}

async function pressSpace(page) {
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyDown',
        key: ' ',
        code: 'Space',
        windowsVirtualKeyCode: 32,
    });
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyUp',
        key: ' ',
        code: 'Space',
        windowsVirtualKeyCode: 32,
    });
}

async function homeDisclosure(page) {
    return page.evaluate(`(() => {
        const notice = document.querySelector('[data-testid=home-processing-notice]');
        const cards = document.querySelector('[data-testid=tool-card-metadata]');
        if (!notice || !cards) return null;
        const rect = notice.getBoundingClientRect();
        const style = getComputedStyle(notice);
        return {
            text: notice.innerText.replace(/\\s+/g, ' ').trim(),
            beforeCards: Boolean(notice.compareDocumentPosition(cards) & Node.DOCUMENT_POSITION_FOLLOWING),
            visible: style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && rect.top < innerHeight && rect.bottom > 0,
        };
    })()`);
}

async function dispatchSyntheticDrop(page, selector, fileName, bytes, mimeType) {
    const base64 = Buffer.from(bytes).toString('base64');
    await page.evaluate(`(() => {
        const target = document.querySelector(${JSON.stringify(selector)});
        if (!target) throw Error('The synthetic drop target is missing.');
        const binary = atob(${JSON.stringify(base64)});
        const contents = Uint8Array.from(binary, character => character.charCodeAt(0));
        const file = new File([contents], ${JSON.stringify(fileName)}, { type: ${JSON.stringify(mimeType)} });
        const transfer = new DataTransfer();
        transfer.items.add(file);
        target.dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: transfer }));
        target.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: transfer }));
        return true;
    })()`);
}

function createSyntheticTiff(temporaryRoot) {
    const fixturePath = path.join(temporaryRoot, 'disclosure-border.tiff');
    const result = spawnSync(
        process.env.PYTHON || 'python3',
        ['-c', 'from PIL import Image; import sys; Image.new("RGB", (20, 12), (45, 90, 120)).save(sys.argv[1], format="TIFF")', fixturePath],
        {
            cwd: path.resolve(__dirname, '../..'),
            env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
            encoding: 'utf8',
        },
    );
    assert.equal(result.status, 0, result.stderr || 'Could not create a synthetic TIFF fixture.');
    return fixturePath;
}

async function requestEntry(page, url, afterIndex = 0) {
    return page.until(
        () => page.evaluate(`window.toolkitRequests.slice(${afterIndex}).filter(request => request.url === ${JSON.stringify(url)} && request.done).at(-1) || null`),
        `completed ${url} request`,
    );
}

async function removeSource(page, fileName) {
    const removeLabel = `Remove ${fileName}`;
    const selectLabel = `Select ${fileName}`;
    const selector = `button[aria-label=${JSON.stringify(removeLabel)}]`;
    await page.evaluate(`document.querySelector(${JSON.stringify(selector)})?.focus()`);
    await page.click(selector);
    await page.until(
        () => page.evaluate(`!Array.from(document.querySelectorAll('button[aria-label]')).some(button => button.getAttribute('aria-label') === ${JSON.stringify(selectLabel)})`),
        `remove synthetic ${path.extname(fileName).slice(1)} source`,
    );
}

async function waitForJob(page, jobId) {
    let latestJob = null;
    await page.until(async () => {
        const response = await fetch(new URL(`/api/jobs/${encodeURIComponent(jobId)}`, page.origin));
        if (!response.ok) return false;
        latestJob = await response.json();
        return latestJob.status === 'succeeded' || latestJob.status === 'failed';
    }, 'synthetic export job completion', { timeoutMs: 30000, pollMs: 100 });
    assert.equal(latestJob.status, 'succeeded', 'The synthetic export completes successfully.');
    return latestJob;
}

async function fakeAddressLookup(page, action) {
    await page.evaluate(`(() => {
        window.__disclosurePreviousFetch = window.fetch;
        window.__disclosureLookups = [];
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url === '/api/location/resolve') {
                const payload = typeof init.body === 'string' ? JSON.parse(init.body) : {};
                window.__disclosureLookups.push(payload.address || '');
                return new Response(JSON.stringify({ latitude: 40.125, longitude: -73.875 }), {
                    status: 200,
                    headers: { 'Content-Type': 'application/json' },
                });
            }
            return window.__disclosurePreviousFetch(input, init);
        };
    })()`);
    try {
        await action();
    } finally {
        await page.evaluate(`(() => {
            window.fetch = window.__disclosurePreviousFetch;
            delete window.__disclosurePreviousFetch;
        })()`);
    }
}

async function scenarioDisclosure(page) {
    await openHome(page);
    assert.equal(await requestCount(page), 0, 'A fresh home has sent no processing request.');

    const desktopHome = await homeDisclosure(page);
    assert(desktopHome, 'Home displays processing guidance before intake.');
    assert(desktopHome.visible, 'The home disclosure is visible on desktop.');
    assert(desktopHome.beforeCards, 'The home disclosure appears before the drop targets.');
    const homeText = desktopHome.text;
    assert.match(homeText, /Metadata and Palette previews send.*server/i);
    assert.match(homeText, /QR.*reference/i);
    assert.match(homeText, /Border.*browser.*server/i);
    assert.match(homeText, /Nominatim/i);
    assert.match(homeText, /both coordinates.*skip/i);
    assert.match(homeText, /Saved results.*stored.*server/i);
    assert.match(homeText, /anyone with the link can view/i);

    await page.rpc('Emulation.setDeviceMetricsOverride', {
        width: 375,
        height: 812,
        deviceScaleFactor: 1,
        mobile: true,
    });
    await page.delay(150);
    const mobileHome = await homeDisclosure(page);
    assert(mobileHome?.visible, 'The home disclosure is visible on a narrow mobile viewport.');
    assert(mobileHome.beforeCards, 'Mobile users see processing guidance before the drop targets.');
    assert(await page.evaluate('document.documentElement.scrollWidth <= 375'), 'Home fits the narrow viewport.');
    assert.equal(await requestCount(page), 0, 'Responsive layout changes do not send processing requests.');

    await page.rpc('Emulation.setDeviceMetricsOverride', {
        width: 1060,
        height: 1000,
        deviceScaleFactor: 1,
        mobile: false,
    });
    await page.evaluate("document.querySelector('[data-testid=tool-card-metadata]').focus()");
    assert.equal(
        await page.evaluate("document.activeElement?.getAttribute('data-testid') === 'tool-card-metadata'"),
        true,
        'The Metadata card is keyboard focusable.',
    );
    await pressSpace(page);
    await page.until(() => page.evaluate("location.pathname === '/metadata' && !!document.querySelector('[data-testid=dock-file-input]')"), 'keyboard Metadata navigation');
    assert.equal(await requestCount(page), 0, 'Keyboard navigation does not transfer a photo.');
    const emptyDockText = await page.evaluate("document.querySelector('[data-testid=intake-preview-notice]')?.innerText || ''");
    assert.match(emptyDockText, /Metadata and Palette previews send the selected photo to the server/, 'The empty dock also explains staging before intake.');
    await page.click('[data-testid=brand-home]');
    await page.until(() => page.evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-metadata]')"), 'home before Metadata card drop');

    const metadataStart = await requestCount(page);
    await dispatchSyntheticDrop(page, '[data-testid=tool-card-metadata]', 'disclosure-metadata.png', makeTinyPngFixture(), 'image/png');
    await page.until(() => page.evaluate(`
        location.pathname === '/metadata' &&
        window.toolkitRequests.some(request => request.url === '/api/preview-sources' && request.done && request.response?.source_id) &&
        window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200) &&
        !!document.querySelector('[data-testid=metadata-address]')
    `), 'Metadata card-drop staging and preview');
    const metadataDelta = await page.evaluate(`window.toolkitRequests.slice(${metadataStart}).map(request => request.url)`);
    assert.equal(metadataDelta.filter(url => url === '/api/preview-sources').length, 1, 'Metadata card drop stages one synthetic source.');
    assert.equal(metadataDelta.filter(url => url === '/api/previews/metadata').length, 1, 'Metadata card drop requests one server preview.');
    assert.equal(metadataDelta.some(url => url === '/process-image' || url === '/process-images'), false, 'Metadata intake does not generate an export.');

    const dockText = await page.evaluate("document.querySelector('[data-testid=intake-preview-notice]')?.innerText || ''");
    assert.match(dockText, /Metadata and Palette previews send the selected photo to the server/);
    assert.match(dockText, /QR.*reference/i);
    assert.match(dockText, /Border.*browser.*preview.*server/i);
    assert.match(dockText, /Saved results.*stored.*server/i);
    assert.match(dockText, /anyone with the link can view/i);

    await page.rpc('Emulation.setDeviceMetricsOverride', {
        width: 390,
        height: 844,
        deviceScaleFactor: 1,
        mobile: true,
    });
    await page.evaluate("document.querySelector('[data-testid=metadata-address]').scrollIntoView({ block: 'center' })");
    const mobileAddress = await page.evaluate(`(() => {
        const input = document.querySelector('[data-testid=metadata-address]');
        const help = document.getElementById('metadata-location-help');
        const rect = help?.getBoundingClientRect();
        const style = help ? getComputedStyle(help) : null;
        return {
            visible: Boolean(help && style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0 && rect.top < innerHeight && rect.bottom > 0),
            described: (input?.getAttribute('aria-describedby') || '').split(/\\s+/).includes('metadata-location-help'),
            text: help?.innerText.replace(/\\s+/g, ' ').trim() || '',
        };
    })()`);
    assert(mobileAddress.visible, 'Address lookup guidance is visible on a narrow mobile viewport.');
    assert(mobileAddress.described, 'The address field references its guidance with aria-describedby.');
    assert.match(mobileAddress.text, /Nominatim/);
    assert.match(mobileAddress.text, /latitude and longitude.*skip/i);
    assert(await page.evaluate('document.documentElement.scrollWidth <= 390'), 'Metadata guidance fits the narrow viewport.');

    await page.rpc('Emulation.setDeviceMetricsOverride', {
        width: 1060,
        height: 1000,
        deviceScaleFactor: 1,
        mobile: false,
    });
    await fakeAddressLookup(page, async () => {
        await page.setInput('[data-testid=latitude]', '12.34');
        await page.setInput('[data-testid=longitude]', '56.78');
        await page.setInput('[data-testid=metadata-address]', 'Synthetic manual place');
        await page.evaluate("document.querySelector('[data-testid=metadata-address]').focus()");
        await page.click('[data-testid=metadata-title]');
        await page.delay(150);
        assert.equal(await page.evaluate('window.__disclosureLookups.length'), 0, 'Both manual coordinates suppress the address lookup on blur.');

        await page.setInput('[data-testid=latitude]', '');
        await page.setInput('[data-testid=longitude]', '');
        await page.setInput('[data-testid=metadata-address]', 'Synthetic blur place');
        await page.evaluate("document.querySelector('[data-testid=metadata-address]').focus()");
        await page.click('[data-testid=metadata-title]');
        await page.until(() => page.evaluate("window.__disclosureLookups.length === 1 && document.querySelector('[data-testid=latitude]')?.value === '40.125'"), 'fake address lookup after blur');

        await page.setInput('[data-testid=latitude]', '');
        await page.setInput('[data-testid=longitude]', '');
        await page.setInput('[data-testid=metadata-address]', 'Synthetic Enter place');
        await page.evaluate("document.querySelector('[data-testid=metadata-address]').focus()");
        await clickEnter(page);
        await page.until(() => page.evaluate("window.__disclosureLookups.length === 2 && document.querySelector('[data-testid=longitude]')?.value === '-73.875'"), 'fake address lookup after Enter');

        const lookupCount = await page.evaluate('window.__disclosureLookups.length');
        await page.setInput('[data-testid=latitude]', '1.25');
        await page.setInput('[data-testid=longitude]', '2.5');
        await page.setInput('[data-testid=metadata-address]', 'Synthetic manual override');
        await page.evaluate("document.querySelector('[data-testid=metadata-address]').focus()");
        await clickEnter(page);
        await page.delay(200);
        assert.equal(await page.evaluate('window.__disclosureLookups.length'), lookupCount, 'Both manual coordinates suppress the address lookup on Enter.');
    });

    await removeSource(page, 'disclosure-metadata.png');
    await page.click('[data-testid=brand-home]');
    await page.until(() => page.evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-palette]')"), 'home before Palette card drop');

    const paletteStart = await requestCount(page);
    await dispatchSyntheticDrop(page, '[data-testid=tool-card-palette]', 'disclosure-palette.png', makeTinyPngFixture(), 'image/png');
    await page.until(() => page.evaluate(`
        location.pathname === '/palette' &&
        window.toolkitRequests.some(request => request.url === '/api/preview-sources' && request.done && request.response?.source_id) &&
        window.toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200)
    `), 'Palette card-drop staging and preview');
    const paletteDelta = await page.evaluate(`window.toolkitRequests.slice(${paletteStart}).map(request => request.url)`);
    assert.equal(paletteDelta.filter(url => url === '/api/preview-sources').length, 1, 'Palette card drop stages one synthetic source.');
    assert.equal(paletteDelta.filter(url => url === '/api/previews/palette').length, 1, 'Palette card drop requests one server preview.');
    assert.equal(paletteDelta.includes('/api/palette'), false, 'Palette intake does not generate an export by itself.');

    await page.click('[data-testid=palette-generate]');
    const paletteJobRequest = await requestEntry(page, '/api/palette', paletteStart);
    assert.equal(paletteJobRequest.status, 200, 'Palette export is submitted to the server.');
    assert(paletteJobRequest.form?.source_id, 'Palette export reuses the staged source.');
    assert.equal(paletteJobRequest.form?.image, undefined, 'Palette export does not re-upload its staged source.');
    const paletteJob = await waitForJob(page, paletteJobRequest.response.id);
    assert.equal(paletteJob.outputs.length, 1, 'Palette export produces a saved result.');

    await page.click('[data-testid=nav-qrcode]');
    await page.until(() => page.evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-url]')"), 'QR workspace');
    const qrStart = await requestCount(page);
    await page.setInput('[data-testid=qr-url]', 'https://example.invalid/disclosure');
    const qrWithoutReference = await requestEntry(page, '/api/qr-code', qrStart);
    assert.equal(qrWithoutReference.status, 200, 'QR generation without a reference uses the server.');
    assert.equal(qrWithoutReference.form?.reference_image, undefined, 'QR without a reference sends no photo.');
    assert.equal(qrWithoutReference.form?.reference_source_id, undefined, 'QR without a reference sends no source handle.');
    assert.equal(qrWithoutReference.form?.url, 'https://example.invalid/disclosure');
    assert.equal(await page.evaluate(`window.toolkitRequests.slice(${qrStart}).filter(request => request.url === '/api/preview-sources').length`), 0, 'QR without a reference does not stage an image.');

    const referenceValue = await page.evaluate("document.querySelector('[data-testid=qr-reference]')?.options[1]?.value || ''");
    assert(referenceValue, 'A previously staged synthetic image is available as a QR reference.');
    const referenceStart = await requestCount(page);
    await page.setInput('[data-testid=qr-reference]', referenceValue);
    const qrWithReference = await requestEntry(page, '/api/qr-code', referenceStart);
    assert.equal(qrWithReference.status, 200, 'QR generation with a reference uses the staged source.');
    assert(qrWithReference.form?.reference_source_id, 'QR with a reference sends its staged source handle.');
    assert.equal(qrWithReference.form?.reference_image, undefined, 'QR with a staged reference does not re-upload photo bytes.');
    assert.equal(await page.evaluate(`window.toolkitRequests.slice(${referenceStart}).filter(request => request.url === '/api/preview-sources').length`), 0, 'QR reference reuse does not stage a second copy.');

    await removeSource(page, 'disclosure-palette.png');
    await page.click('[data-testid=brand-home]');
    await page.until(() => page.evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-border]')"), 'home before Border card drop');
    await page.until(() => page.evaluate('window.toolkitRequests.every(request => request.done)'), 'settled request log before local Border edits');

    const localBorderStart = await requestCount(page);
    await dispatchSyntheticDrop(page, '[data-testid=tool-card-border]', 'disclosure-border.png', makeTinyPngFixture(), 'image/png');
    await page.until(() => page.evaluate("location.pathname === '/border' && !!document.querySelector('[data-testid=border-live-preview][data-output-size]')"), 'decodable local Border preview');
    const beforeLocalEdits = await requestCount(page);
    assert.equal(beforeLocalEdits, localBorderStart, 'A decodable Border intake stays local.');
    await page.setInput('input[type=range]', '35');
    await page.setInput('select.field', 'Default');
    await page.until(() => page.evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size')"), 'local Border geometry edit');
    await page.delay(250);
    assert.equal(await requestCount(page), beforeLocalEdits, 'Decodable Border edits make zero server requests.');

    const tiffPath = createSyntheticTiff(page.temporaryRoot);
    await page.setFiles([tiffPath]);
    await page.until(() => page.evaluate("!!document.querySelector('button[aria-label=\\\"Select disclosure-border.tiff\\\"]')"), 'synthetic TIFF intake');
    await page.evaluate(`document.querySelector(${JSON.stringify('button[aria-label="Select disclosure-border.tiff"]')})?.click()`);
    await page.until(() => page.evaluate("document.querySelector('[data-testid=border-live-preview] img')?.alt.includes('disclosure-border.tiff')"), 'selected TIFF Border preview');
    const initialTiffDisplay = await page.until(() => page.evaluate(`(() => {
        const image = document.querySelector('[data-testid=border-live-preview] img');
        const request = window.toolkitRequests.find(item => item.url === '/api/preview-sources' && item.form?.image?.name === 'disclosure-border.tiff');
        if (request) return { kind: 'fallback-started' };
        if (image?.complete) return { kind: image.naturalWidth > 0 ? 'native' : 'decode-error' };
        return null;
    })()`), 'native TIFF decode or server fallback', { timeoutMs: 10000, pollMs: 100 });
    if (initialTiffDisplay.kind === 'native') {
        // Keep the real TIFF file but exercise the component's decode-error
        // callback on Chrome versions that can display TIFF natively.
        await page.evaluate(`document.querySelector('[data-testid=border-live-preview] img').dispatchEvent(new Event('error'))`);
        console.log('Chrome decoded the real TIFF natively; dispatched its decode-error callback to cover the server fallback.');
    }
    await page.until(() => page.evaluate("window.toolkitRequests.some(request => request.url === '/api/preview-sources' && request.done && request.form?.image?.name === 'disclosure-border.tiff' && request.response?.source_id)"), 'TIFF server display fallback');
    const tiffSource = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.form?.image?.name === 'disclosure-border.tiff').at(-1)?.response || null");
    assert(tiffSource?.source_id, 'Unsupported TIFF preview registers one staged source.');
    await page.until(() => page.evaluate(`(() => {
        const image = document.querySelector('[data-testid=border-live-preview] img');
        return image?.naturalWidth === 20 && image.src.includes('/api/preview-sources/${encodeURIComponent(tiffSource.source_id)}/display');
    })()`), 'TIFF fallback display image');

    const beforeTiffEdit = await requestCount(page);
    await page.setInput('input[type=range]', '25');
    await page.delay(250);
    assert.equal(await requestCount(page), beforeTiffEdit, 'TIFF Border geometry edits reuse the server display and make no new requests.');
    await page.click('[data-testid=generate-selected]');
    const borderJobRequest = await requestEntry(page, '/white-border', beforeTiffEdit);
    assert.equal(borderJobRequest.status, 202, 'Border export is submitted to the server.');
    assert.equal(borderJobRequest.form?.images, undefined, 'Border export reuses the staged TIFF without another upload.');
    const borderPayload = JSON.parse(borderJobRequest.form.payload);
    assert.deepEqual(borderPayload.sourceIds, [tiffSource.source_id], 'Border export reuses the staged TIFF display source.');
    const borderJob = await waitForJob(page, borderJobRequest.response.id);
    assert.equal(borderJob.outputs.length, 1, 'Border export produces a saved result.');
    assert(new URL(borderJob.results_page_url, page.origin).pathname.startsWith('/results/'), 'The generated result has a shareable saved-results link.');

    const outputFilename = borderJob.outputs[0].output_filename;
    const downloadPath = `/download/${encodeURIComponent(borderJob.id)}/${encodeURIComponent(outputFilename)}`;
    const firstDownload = await fetch(new URL(downloadPath, page.origin));
    assert.equal(firstDownload.status, 200, 'The generated result is independently downloadable.');
    const firstBytes = Buffer.from(await firstDownload.arrayBuffer());
    assert(firstBytes.byteLength > 0, 'The generated download contains output bytes.');

    await removeSource(page, 'disclosure-border.tiff');
    const retainedDownload = await fetch(new URL(downloadPath, page.origin));
    assert.equal(retainedDownload.status, 200, 'The saved result remains downloadable after source removal.');
    const retainedBytes = Buffer.from(await retainedDownload.arrayBuffer());
    assert.deepEqual(retainedBytes, firstBytes, 'Source removal preserves the stored generated bytes.');

    const savedUrl = new URL(borderJob.results_page_url, page.origin);
    await page.navigate(`${savedUrl.pathname}${savedUrl.search}`);
    await page.until(() => page.evaluate("location.pathname.startsWith('/results/') && document.body.innerText.includes('Job outputs') && !!document.querySelector('.preview-panel img')"), 'shared saved-results link after source removal');
    const savedPreviewUrl = await page.evaluate("document.querySelector('.preview-panel img')?.getAttribute('src') || ''");
    assert(savedPreviewUrl, 'The shared results page displays a generated preview.');
    assert.equal(new URL(savedPreviewUrl, page.origin).href, new URL(borderJob.preview_urls[0], page.origin).href, 'The saved page uses the job-provided preview URL.');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed disclosure case: pre-intake desktop/mobile guidance, keyboard access, fake address lookup and manual coordinates, Metadata/Palette staging, QR reference isolation, local Border edits, TIFF fallback/export, retained output storage and shared results link.');
}

module.exports = { scenarioDisclosure };
