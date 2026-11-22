// React workspace smoke regression. Requires Node 22+, Chrome, and the built UI.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const { spawn, spawnSync } = require('node:child_process');

const projectRoot = path.resolve(__dirname, '..');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function freePort() {
    const server = net.createServer();
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const port = server.address().port;
    await new Promise(resolve => server.close(resolve));
    return port;
}
async function until(check, label) {
    const deadline = Date.now() + 30000;
    let lastValue = 'no response';
    while (Date.now() < deadline) {
        try { const value = await check(); lastValue = String(value); if (value) return value; } catch (error) { lastValue = error.message; }
        await delay(100);
    }
    throw new Error('Timed out: ' + label + ' (last check: ' + lastValue + ')');
}

(async () => {
    const browserPath = process.env.CHROME_BIN || [
        'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
        'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
        '/usr/bin/google-chrome', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ].find(candidate => fs.existsSync(candidate));
    assert(browserPath, 'Set CHROME_BIN to your Chrome executable.');
    assert.equal(typeof WebSocket, 'function', 'This check requires Node 22 or newer.');
    const temporaryRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'image-toolkit-react-browser-'));
    const children = [];
    let socket, rpc;
    let serverLog = '';
    let borderDragP95Ms = null;
    let paletteCold32Ms = null;
    let paletteWarmSevenP95Ms = null;
    let metadataTypingMs = null;
    let qrTypingMs = null;
    try {
        const port = await freePort(), debugPort = await freePort();
        const origin = process.env.TOOLKIT_BASE_URL || `http://127.0.0.1:${port}`;
        if (!process.env.TOOLKIT_BASE_URL) {
            const server = spawn(process.env.PYTHON || 'python3', ['-c',
                "import socket; socket.getfqdn = lambda host=None: host or 'localhost'; from unittest.mock import patch; from services.job_store import JobStore; patch.object(JobStore, 'mark_incomplete_jobs_failed').start(); import runpy; runpy.run_path('app.py', run_name='__main__')",
            ], {
                cwd: projectRoot, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
                env: { ...process.env, DEV: '0', HOST: '127.0.0.1', PORT: String(port), PYTHONDONTWRITEBYTECODE: '1', TOOLKIT_TEST_METRICS: '1', TOOLKIT_JOB_STORE: path.join(temporaryRoot, 'jobs'), TOOLKIT_UPLOAD_ROOT: path.join(temporaryRoot, 'uploads', 'jobs'), TOOLKIT_PREVIEW_ROOT: path.join(temporaryRoot, 'preview-sources') },
            });
            server.stdout.on('data', data => { serverLog = (serverLog + data).slice(-6000); });
            server.stderr.on('data', data => { serverLog = (serverLog + data).slice(-6000); });
            children.push(server);
        }
        try {
            await until(async () => (await fetch(origin + '/healthz')).ok, 'Flask startup');
        } catch (error) {
            throw new Error(error.message + '\nFlask output:\n' + serverLog);
        }
        children.push(spawn(browserPath, [
            '--headless=new', '--enable-webgl', '--enable-unsafe-swiftshader', '--use-gl=angle', '--use-angle=swiftshader', '--no-first-run', '--no-default-browser-check',
            '--user-data-dir=' + path.join(temporaryRoot, 'profile'), '--remote-debugging-port=' + debugPort, 'about:blank',
        ], { windowsHide: true, stdio: 'ignore' }));
        let target;
        await until(async () => {
            target = (await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json()).find(item => item.type === 'page');
            return !!target;
        }, 'Chrome startup');
        socket = new WebSocket(target.webSocketDebuggerUrl);
        await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
        let id = 0;
        const pending = new Map(), browserErrors = [];
        socket.onmessage = ({ data }) => {
            const message = JSON.parse(data);
            if (message.method === 'Runtime.exceptionThrown') browserErrors.push(message.params.exceptionDetails);
            if (pending.has(message.id)) {
                const { resolve, reject } = pending.get(message.id);
                pending.delete(message.id);
                if (message.error) reject(Error(JSON.stringify(message.error))); else resolve(message.result);
            }
        };
        rpc = (method, params = {}) => new Promise((resolve, reject) => {
            const number = ++id;
            pending.set(number, { resolve, reject });
            socket.send(JSON.stringify({ id: number, method, params }));
        });
        async function evaluate(expression) {
            const result = await rpc('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
            if (result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
            return result.result.value;
        }
        async function click(selector) {
            const point = await evaluate(`(async () => {
                const element = document.querySelector(${JSON.stringify(selector)});
                if (!element || element.matches(':disabled')) throw Error('Cannot click ${selector}');
                element.scrollIntoView({ block: 'center', behavior: 'instant' });
                await new Promise(requestAnimationFrame);
                const rect = element.getBoundingClientRect();
                return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
            })()`);
            await rpc('Input.dispatchMouseEvent', { type: 'mousePressed', ...point, button: 'left', clickCount: 1 });
            await rpc('Input.dispatchMouseEvent', { type: 'mouseReleased', ...point, button: 'left', clickCount: 1 });
            await evaluate('new Promise(requestAnimationFrame)').catch(() => {});
        }
        async function setText(selector, value) {
            return setInput(selector, value);
        }
        async function setInput(selector, value) {
            return evaluate(`(() => {
                const element = document.querySelector(${JSON.stringify(selector)});
                const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value').set;
                setter.call(element, ${JSON.stringify(value)});
                element.dispatchEvent(new Event('input', { bubbles: true }));
                element.dispatchEvent(new Event('change', { bubbles: true }));
                return element.value;
            })()`);
        }
        async function setFiles(files) {
            const { root } = await rpc('DOM.getDocument', { depth: -1 });
            const { nodeId } = await rpc('DOM.querySelector', {
                nodeId: root.nodeId,
                selector: '[data-testid=dock-file-input]',
            });
            assert(nodeId, 'The workspace upload input is available.');
            await rpc('DOM.setFileInputFiles', { files, nodeId });
            await evaluate("document.querySelector('[data-testid=dock-file-input]').dispatchEvent(new Event('change', { bubbles: true }))");
        }

        await rpc('Runtime.enable');
        await rpc('Page.enable');
        await rpc('Emulation.setDeviceMetricsOverride', { width: 1060, height: 1000, deviceScaleFactor: 1, mobile: false });
        await rpc('Page.navigate', { url: origin + '/' });
        await until(() => evaluate("document.readyState === 'complete' && !!document.querySelector('[data-testid=tool-card-qrcode]')"), 'redesigned home');
        await evaluate(`window.toolkitRequests = [];
            const nativeFetch = window.fetch;
            window.fetch = async (input, init = {}) => {
                const url = typeof input === 'string' ? input : input.url;
                let entry;
                if (url.startsWith('/api/') || url.startsWith('/process-') || url.startsWith('/white-border')) {
                    const body = init.body;
                    const form = body instanceof FormData ? Object.fromEntries([...body.entries()].map(([key, value]) => [key, value instanceof File ? { name: value.name, type: value.type, size: value.size } : value])) : null;
                    let payload = null;
                    if (typeof body === 'string') { try { payload = JSON.parse(body); } catch {} }
                    entry = { url, form, payload, done: false };
                    window.toolkitRequests.push(entry);
                }
                const response = await nativeFetch(input, init);
                if (entry && response.headers.get('content-type')?.includes('application/json')) entry.response = await response.clone().json();
                if (entry) { entry.status = response.status; entry.done = true; }
                return response;
            };`);
        await delay(400);
        assert.equal(await evaluate('toolkitRequests.length'), 0, 'Opening the workspace sends no processing requests.');
        assert.equal(await evaluate("document.querySelectorAll('[data-testid=dock-file-input]').length"), 0, 'The empty home has no hidden sample workspace.');

        await click('[data-testid=theme-toggle]');
        assert.equal(await evaluate("getComputedStyle(document.querySelector('#root').firstElementChild).backgroundColor"), 'rgb(9, 9, 11)', 'Dark theme changes the page canvas.');
        await click('[data-testid=theme-toggle]');

        await click('[data-testid=tool-card-qrcode]');
        await until(() => evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-url]')"), 'QR screen navigation');
        await evaluate('history.back()');
        await until(() => evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-qrcode]')"), 'Back navigation to home');
        await evaluate('history.forward()');
        await until(() => evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-generate]')"), 'Forward navigation to QR screen');
        await delay(300);
        assert.equal(await evaluate('toolkitRequests.length'), 0, 'Tool navigation sends no processing requests.');

        const url = 'https://example.com/print?edition=7#details';
        await click('[data-testid=qr-transparent]');
        await evaluate(`{
            window.qrOriginalFetch = window.fetch;
            window.qrFailureInjectionCalls = 0;
            window.fetch = async (input, init) => {
                const requestUrl = typeof input === 'string' ? input : input.url;
                if (requestUrl === '/api/qr-code' && window.qrFailureInjectionCalls++ === 0) {
                    return new Response(JSON.stringify({ error: 'temporary preview failure' }), {
                        status: 503, headers: { 'Content-Type': 'application/json' },
                    });
                }
                return window.qrOriginalFetch(input, init);
            };
        }`);
        await setText('[data-testid=qr-url]', url);
        assert.equal(await evaluate("document.querySelector('[data-testid=qr-generate]').disabled"), false);
        await click('[data-testid=qr-generate]');
        await until(() => evaluate("document.querySelector('[data-testid=qr-generate]').disabled === false && document.querySelector('[role=alert]')?.textContent.includes('temporary preview failure')"), 'failed QR preview with a retryable Generate button');
        await click('[data-testid=qr-generate]');
        await until(() => evaluate("toolkitRequests[0]?.response && !document.querySelector('[data-testid=qr-generate]').disabled && !!document.querySelector('img[alt=\"Generated QR code\"]')"), 'backend QR preview');
        assert.equal(await evaluate('window.qrFailureInjectionCalls'), 2, 'Generate retries the failed preview without requiring a draft edit.');
        await evaluate('window.fetch = window.qrOriginalFetch');
        const firstRequest = await evaluate('toolkitRequests[0].form');
        const firstQrResult = await evaluate('toolkitRequests[0].response');
        assert.equal(firstRequest.url, url);
        assert.equal(firstRequest.format, 'png');
        assert.equal(firstRequest.transparent_background, 'true');
        assert.equal(firstRequest.reference_image, undefined);
        assert.equal(firstQrResult.transparent_background, true);
        assert(firstQrResult.warning.includes('Transparent background'), 'The transparent export reports its surface-dependent contrast warning.');
        assert.equal(firstQrResult.mime_type, 'image/png');
        assert(await evaluate("document.querySelector('img[alt=\"Generated QR code\"]').src.startsWith('data:image/png')"));
        await setText('[data-testid=qr-url]', '');
        await until(() => evaluate("!document.querySelector('.preview-panel img')"), 'clear stale QR preview after its URL is removed');
        assert.equal(await evaluate("document.querySelector('[data-testid=qr-generate]').disabled"), true);
        await setText('[data-testid=qr-url]', url);
        await until(() => evaluate("document.querySelector('img[alt=\"Generated QR code\"]')?.src.startsWith('data:image/png')"), 'restore cached QR preview after clearing the URL');

        const initialColors = await evaluate(`({ foreground: document.querySelector('[data-testid=qr-foreground]').value, background: document.querySelector('[data-testid=qr-background]').value })`);
        await setInput('[data-testid=qr-foreground]', '#ff0000');
        assert.equal(await evaluate("!document.querySelector('[data-testid=qr-download]') || document.querySelector('[data-testid=qr-download]').disabled"), true, 'Manual edits disable QR download until Apply.');
        await click('[data-testid=qr-apply-colors]');
        await until(() => evaluate("toolkitRequests[1]?.response && !document.querySelector('[data-testid=qr-download]').disabled"), 'manual QR color application');
        const applied = await evaluate('toolkitRequests[1].form');
        const appliedResult = await evaluate('toolkitRequests[1].response');
        assert.equal(applied.foreground, '#ff0000');
        assert.equal(applied.reference_image, undefined, 'Applying colors does not upload the reference again.');
        assert.equal(appliedResult.foreground.toLowerCase(), applied.foreground.toLowerCase());
        await click('[data-testid=qr-reset-colors]');
        const resetColors = await evaluate(`({ foreground: document.querySelector('[data-testid=qr-foreground]').value, background: document.querySelector('[data-testid=qr-background]').value })`);
        assert.deepEqual(resetColors, initialColors);
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length"), 2, 'Reset reuses the cached automatic QR preview.');
        await click('[data-testid=qr-generate]');
        assert.equal(await evaluate("document.querySelector('[data-testid=qr-download]').disabled"), false, 'Generate promotes the cached QR bytes without another encode.');

        await setInput('[data-testid=qr-format]', 'JPEG');
        assert.equal(await evaluate("document.querySelector('[data-testid=qr-transparent]')"), null, 'JPEG clears transparency mode.');
        await click('[data-testid=qr-generate]');
        await until(() => evaluate("toolkitRequests[2]?.response && !document.querySelector('[data-testid=qr-generate]').disabled"), 'JPEG QR generation');
        const jpegRequest = await evaluate('toolkitRequests[2].form');
        assert.equal(jpegRequest.format, 'jpeg');
        assert.equal(jpegRequest.transparent_background, 'false');
        assert(await evaluate("document.querySelector('img[alt=\"Generated QR code\"]').src.startsWith('data:image/jpeg')"));

        const obsoleteQrUrl = 'https://example.com/pending-obsolete?state=old';
        const finalQrUrl = 'https://example.com/final-live?edition=12#ship';
        await evaluate(`{
            const previousFetch = window.fetch;
            window.fetchBeforePendingQr = previousFetch;
            window.holdObsoleteQrResponse = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                const entry = window.toolkitRequests.filter(item => item.url === '/api/qr-code').at(-1);
                if (url === '/api/qr-code' && entry?.form?.url === '${obsoleteQrUrl}' && window.holdObsoleteQrResponse) {
                    window.holdObsoleteQrResponse = false;
                    await new Promise(resolve => { window.releaseObsoleteQrResponse = resolve; });
                }
                return response;
            };
        }`);
        const qrRequestsBeforePendingEdit = await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length");
        await setText('[data-testid=qr-url]', obsoleteQrUrl);
        await until(() => evaluate("typeof window.releaseObsoleteQrResponse === 'function'"), 'held obsolete QR response');
        const obsoleteQrRequest = await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').at(-1)");
        assert.equal(obsoleteQrRequest.form.url, obsoleteQrUrl);
        await setText('[data-testid=qr-url]', finalQrUrl);
        await setInput('[data-testid=qr-format]', 'PNG');
        await setInput('[data-testid=qr-foreground]', '#202020');
        await setInput('[data-testid=qr-background]', '#F4F1EA');
        await click('[data-testid=qr-generate]');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length"), qrRequestsBeforePendingEdit + 1, 'Editing while the earlier encode is pending does not overlap another encode.');
        await evaluate('window.releaseObsoleteQrResponse()');
        const finalQrRequest = await until(() => evaluate(`toolkitRequests.filter(request => request.url === '/api/qr-code' && request.form?.url === '${finalQrUrl}' && request.response).at(-1) || ''`), 'latest QR request after pending edits');
        await until(() => evaluate(`document.querySelector('img[alt="Live QR code preview"]')?.src === ${JSON.stringify(finalQrRequest.response.image_data_url)} && !document.querySelector('[data-testid=qr-download]').disabled`), 'latest QR preview promoted for download');
        assert.equal(finalQrRequest.form.format, 'png');
        assert.equal(finalQrRequest.form.transparent_background, 'false');
        assert.equal(finalQrRequest.form.foreground, '#202020');
        assert.equal(finalQrRequest.form.background, '#f4f1ea');
        assert.equal(finalQrRequest.response.url, finalQrUrl);
        assert.equal(finalQrRequest.response.transparent_background, false);
        assert.equal(finalQrRequest.response.foreground, '#202020');
        assert.equal(finalQrRequest.response.background, '#F4F1EA');
        assert.equal(finalQrRequest.response.warning, null, 'Final colors have sufficient contrast and no warning.');
        assert.equal(finalQrRequest.response.notice, null);
        assert.equal(await evaluate("document.querySelector('img[alt=\"Generated QR code\"]')?.src"), finalQrRequest.response.image_data_url, 'The old QR response does not replace the submitted final result.');
        const qrRequestCountAtFinalPreview = await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length");
        assert.equal(qrRequestCountAtFinalPreview, qrRequestsBeforePendingEdit + 2, 'Only the obsolete request and the final request were encoded.');
        await click('[data-testid=qr-generate]');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length"), qrRequestCountAtFinalPreview, 'Matching Generate promotes cached QR bytes without a second encode.');
        await evaluate(`{
            window.qrDownloadCapture = null;
            window.nativeAnchorClick = HTMLAnchorElement.prototype.click;
            HTMLAnchorElement.prototype.click = function() {
                if (this.download?.startsWith('qr-code.')) window.qrDownloadCapture = { href: this.href, filename: this.download };
                else window.nativeAnchorClick.call(this);
            };
        }`);
        await click('[data-testid=qr-download]');
        const finalQrDownload = await evaluate('window.qrDownloadCapture');
        assert.deepEqual(finalQrDownload, { href: finalQrRequest.response.image_data_url, filename: 'qr-code.png' }, 'The download promotes the exact live preview data URL.');
        const downloadedQrBytes = Buffer.from(finalQrDownload.href.split(',', 2)[1], 'base64');
        const previewQrBytes = Buffer.from(finalQrRequest.response.image_data_url.split(',', 2)[1], 'base64');
        assert(downloadedQrBytes.equals(previewQrBytes), 'Downloaded QR bytes match the final preview bytes.');
        const finalQrPath = path.join(temporaryRoot, 'final-live-qr.png');
        fs.writeFileSync(finalQrPath, downloadedQrBytes);
        const qrScan = spawnSync(process.env.PYTHON || 'python3', ['-c', 'import cv2, sys; image = cv2.imread(sys.argv[1]); decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(image); print(decoded)', finalQrPath], {
            cwd: projectRoot,
            env: { ...process.env, LOKY_MAX_CPU_COUNT: '4', PYTHONDONTWRITEBYTECODE: '1' },
            encoding: 'utf8',
        });
        assert.equal(qrScan.status, 0, qrScan.stderr || 'OpenCV QR scan exited unsuccessfully.');
        assert.equal(qrScan.stdout.trim(), finalQrUrl, 'A decoder scans the downloaded final QR to the expected URL.');
        await evaluate('HTMLAnchorElement.prototype.click = window.nativeAnchorClick; window.fetch = window.fetchBeforePendingQr');
        if (process.env.LIVE_PREVIEW_T9_PENDING_ONLY === '1') {
            assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length"), qrRequestsBeforePendingEdit + 2);
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log(`Passed pending QR edits and actual scan of ${finalQrUrl}; preview/download bytes matched and matching Generate did not re-encode.`);
            return;
        }

        // Exercise a tiny original through the Flask job route, then reload its
        // saved-result route and return to it with browser Back.
        const imagePath = path.join(temporaryRoot, 'tiny.png');
        fs.writeFileSync(imagePath, pngFixture());
        await click('[data-testid=brand-home]');
        await click('[data-testid=tool-card-metadata]');
        await until(() => evaluate("location.pathname === '/metadata' && !!document.querySelector('[data-testid=dock-file-input]')"), 'metadata workspace');
        assert(await evaluate("!document.querySelector('[data-testid=metadata-title]') && document.querySelector('[data-testid=intake-preview-notice]')?.textContent.includes('Metadata and Palette previews send the selected photo to the server')"), 'The shared intake explains server previewing before the first upload.');
        await rpc('DOM.enable');
        const t6MetricsBefore = await (await fetch(origin + '/__test__/preview-metrics')).json();
        await setFiles([imagePath]);
        await until(() => evaluate("!!document.querySelector('[data-testid=latitude]') && document.querySelector('[data-testid=latitude]').value === ''"), 'uploaded source and metadata controls');
        const processingRequests = () => evaluate("toolkitRequests.filter(request => request.url === '/process-image' || request.url === '/process-images').length");
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/preview-sources' && request.response?.source_id) && toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200) && document.querySelector('.preview-panel img')?.src.startsWith('blob:')"), 'automatic Original live preview');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources').length"), 1, 'The first selected image is staged once.');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-style-original]').getAttribute('aria-pressed')"), 'true');
        if (process.env.LIVE_PREVIEW_T6_ONLY === '1') {
            const batchPath = path.join(temporaryRoot, 'batch-second.png');
            fs.writeFileSync(batchPath, pngFixture());
            await setFiles([batchPath]);
            await until(() => evaluate("!!document.querySelector('button[aria-label=\"Select batch-second.png\"]') && document.body.innerText.includes('1 / 2')"), 'two-image Metadata batch with its first item selected');

            const waitForMetadataDraftPreview = (style, title = 'tiny') => until(() => evaluate(`toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.overlayStyle === '${style}' && request.payload?.settings?.photoName === ${JSON.stringify(title)}) && document.querySelector('.preview-panel img')?.src.startsWith('blob:')`), `${style} preview for ${title}`);
            const selectStyleAndWaitForNewPreview = async (style, title = 'tiny') => {
                const previousUrl = await evaluate("document.querySelector('.preview-panel img')?.src || ''");
                await evaluate(`document.querySelector('[data-testid=metadata-style-${style}]').click()`);
                await waitForMetadataDraftPreview(style, title);
                await until(() => evaluate(`document.querySelector('.preview-panel img')?.src !== ${JSON.stringify(previousUrl)} && !document.body.innerText.includes('Updating live preview…')`), `painted ${style} preview for ${title}`);
                return evaluate("document.querySelector('.preview-panel img').src");
            };
            const cardPreviewUrl = await selectStyleAndWaitForNewPreview('card');
            const overlayPreviewUrl = await selectStyleAndWaitForNewPreview('overlay');
            const filmPreviewUrl = await selectStyleAndWaitForNewPreview('film');
            assert(cardPreviewUrl.startsWith('blob:') && overlayPreviewUrl.startsWith('blob:') && filmPreviewUrl.startsWith('blob:'));

            const metadataRequestCountBeforeWarmSelect = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata').length");
            const warmPaintSamples = [];
            for (let index = 0; index < 6; index++) {
                const style = index % 2 === 0 ? 'card' : 'film';
                const previewUrl = style === 'card' ? cardPreviewUrl : filmPreviewUrl;
                const started = await evaluate('performance.now()');
                await evaluate(`document.querySelector('[data-testid=metadata-style-${style}]').click()`);
                await until(() => evaluate(`document.querySelector('[data-testid=metadata-style-${style}]').getAttribute('aria-pressed') === 'true' && document.querySelector('.preview-panel img')?.src === ${JSON.stringify(previewUrl)}`), `warm ${style} preview selection`);
                await evaluate('new Promise(requestAnimationFrame)');
                warmPaintSamples.push((await evaluate('performance.now()')) - started);
            }
            warmPaintSamples.sort((left, right) => left - right);
            const warmSelectionPaintP95Ms = warmPaintSamples[Math.ceil(warmPaintSamples.length * 0.95) - 1];
            assert(warmSelectionPaintP95Ms <= 250, `Warm Metadata selection-to-paint p95 was ${warmSelectionPaintP95Ms.toFixed(1)} ms.`);
            assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata').length"), metadataRequestCountBeforeWarmSelect, 'Warm style selection makes no second render request.');
            if (await evaluate("document.querySelector('[data-testid=metadata-style-film]').getAttribute('aria-pressed') !== 'true'")) {
                await evaluate("document.querySelector('[data-testid=metadata-style-film]').click()");
                await until(() => evaluate("document.querySelector('[data-testid=metadata-style-film]').getAttribute('aria-pressed') === 'true' && document.querySelector('.preview-panel img')?.src === " + JSON.stringify(filmPreviewUrl)), 'restore Film before Generate');
            }
            await setInput('[data-testid=latitude]', '0');
            await setInput('[data-testid=longitude]', '0');
            await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.latitude === '0' && request.payload?.settings?.longitude === '0')"), 'complete location for Metadata Generate');
            const beforeFirstTitlePreview = await evaluate("document.querySelector('.preview-panel img')?.src || ''");
            await setInput('[data-testid=metadata-title]', 'First submitted title');
            await waitForMetadataDraftPreview('film', 'First submitted title');
            await until(() => evaluate(`document.querySelector('.preview-panel img')?.src !== ${JSON.stringify(beforeFirstTitlePreview)} && !document.body.innerText.includes('Updating live preview…')`), 'painted first submitted title preview');
            const beforeFirstT6Generate = await (await fetch(origin + '/__test__/preview-metrics')).json();
            assert.equal(beforeFirstT6Generate.sources.uploads - t6MetricsBefore.sources.uploads, 1, 'Only the selected photo is staged during preview edits.');
            assert.equal(beforeFirstT6Generate.analysis.palette_fits - t6MetricsBefore.analysis.palette_fits, 2, 'Original performs its seven-color fit once and Card/Overlay/Film share one six-color fit.');
            assert.equal(beforeFirstT6Generate.jobs - t6MetricsBefore.jobs, 0, 'Edits create no saved jobs.');
            assert.equal(await processingRequests(), 0);

            await click('[data-testid=generate-selected]');
            const firstT6JobRequest = await until(() => evaluate("toolkitRequests.filter(request => request.url === '/process-image').at(-1)?.done ? toolkitRequests.filter(request => request.url === '/process-image').at(-1) : ''"), 'first T6 Metadata request');
            assert.equal(firstT6JobRequest.status, 202, JSON.stringify(firstT6JobRequest.response));
            const firstT6JobId = firstT6JobRequest.response.id;
            const firstT6SubmittedPayload = JSON.parse(firstT6JobRequest.form.payload);
            assert.equal(firstT6SubmittedPayload.photoName, 'First submitted title');
            await until(() => evaluate(`document.querySelector('.preview-panel img')?.getAttribute('src')?.includes('/${firstT6JobId}/') && !document.querySelector('[data-testid=generated-download]').disabled`), 'first T6 result');
            const afterFirstT6Generate = await (await fetch(origin + '/__test__/preview-metrics')).json();
            assert.equal(afterFirstT6Generate.jobs - t6MetricsBefore.jobs, 1, 'Generate creates exactly one saved job.');
            const firstT6Job = await (await fetch(origin + '/api/jobs/' + firstT6JobId)).json();
            assert.equal(firstT6Job.status, 'succeeded');
            assert.equal(firstT6Job.outputs[0].metadata_options.overlayStyle, 'film');
            assert.equal(firstT6Job.outputs[0].photo_title, 'First submitted title');
            const compareToggle = "[...document.querySelectorAll('button')].find(button => button.textContent.includes('Compare original') || button.textContent.includes('Show generated'))";
            await evaluate(`${compareToggle}.click()`);
            const originalSourceUrl = await evaluate("document.querySelector('button[aria-label=\"Select tiny.png\"] img')?.src");
            assert.equal(await evaluate("document.querySelector('.preview-panel img')?.src"), originalSourceUrl, 'Compare Original shows the retained upload.');
            await evaluate(`${compareToggle}.click()`);
            assert(await evaluate(`document.querySelector('.preview-panel img')?.src.includes('/${firstT6JobId}/')`), 'The saved output returns after Compare Original closes.');

            await evaluate(`{
                const previousFetch = window.fetch;
                window.holdT6SubmittedPreview = true;
                window.fetch = async (input, init) => {
                    const response = await previousFetch(input, init);
                    const url = typeof input === 'string' ? input : input.url;
                    let payload = null;
                    if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                    if (url === '/api/previews/metadata' && payload?.settings?.photoName === 'Second submitted title' && window.holdT6SubmittedPreview) {
                        window.holdT6SubmittedPreview = false;
                        await new Promise(resolve => { window.releaseT6SubmittedPreview = resolve; });
                    }
                    return response;
                };
            }`);
            await setInput('[data-testid=metadata-title]', 'Second submitted title');
            await until(() => evaluate("typeof window.releaseT6SubmittedPreview === 'function'"), 'preview held before the second Generate');
            assert(await evaluate("document.body.innerText.includes('Updating live preview…')"), 'The second Generate starts with a Metadata preview pending.');
            await click('[data-testid=generate-selected]');
            const secondT6JobRequest = await until(() => evaluate("toolkitRequests.filter(request => request.url === '/process-image').at(-1)?.response?.id ? toolkitRequests.filter(request => request.url === '/process-image').at(-1) : ''"), 'second T6 Metadata submission');
            const secondT6JobId = secondT6JobRequest.response.id;
            const submittedSecondT6Payload = JSON.parse(secondT6JobRequest.form.payload);
            assert.equal(submittedSecondT6Payload.photoName, 'Second submitted title');
            const beforeLatestTitlePreview = await evaluate("document.querySelector('.preview-panel img')?.src || ''");
            await setInput('[data-testid=metadata-title]', 'Latest working draft');
            assert.equal(await evaluate("document.querySelector('[data-testid=metadata-title]').value"), 'Latest working draft', 'Editing remains available while the second job is processing.');
            await evaluate('window.releaseT6SubmittedPreview()');
            await until(() => evaluate(`toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'Latest working draft') && document.querySelector('.preview-panel img')?.src.startsWith('blob:') && document.querySelector('.preview-panel img')?.src !== ${JSON.stringify(beforeLatestTitlePreview)} && !document.body.innerText.includes('Updating live preview…')`), 'latest title preview after the obsolete response');
            await until(async () => (await (await fetch(origin + '/api/jobs/' + secondT6JobId)).json()).status === 'succeeded', 'second T6 result completion');
            const secondT6Job = await (await fetch(origin + '/api/jobs/' + secondT6JobId)).json();
            assert.equal(secondT6Job.outputs[0].metadata_options.overlayStyle, 'film');
            assert.equal(secondT6Job.outputs[0].photo_title, 'Second submitted title');
            assert.equal(await evaluate("document.querySelector('[data-testid=metadata-title]').value"), 'Latest working draft');
            assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true, 'The output from the submitted title is stale after the newer edit.');
            const afterSecondT6Generate = await (await fetch(origin + '/__test__/preview-metrics')).json();
            assert.equal(afterSecondT6Generate.sources.uploads - t6MetricsBefore.sources.uploads, 1);
            assert.equal(afterSecondT6Generate.analysis.palette_fits - t6MetricsBefore.analysis.palette_fits, 2);
            assert.equal(afterSecondT6Generate.jobs - t6MetricsBefore.jobs, 2);
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log(`Passed Metadata T6 workflow: one selected-source upload, one shared six-color fit, two explicit Generate jobs, Compare Original, stale-result protection, and warm selection-to-paint p95 ${warmSelectionPaintP95Ms.toFixed(1)} ms.`);
            return;
        }
        await click('[data-testid=metadata-style-card]');
        await setInput('[data-testid=metadata-theme]', 'slate-dark');
        await click('[data-testid=metadata-show-gps]');
        await click('[data-testid=metadata-show-colors]');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.overlayStyle === 'card' && request.payload?.settings?.themeTone === 'slate-dark' && request.payload?.settings?.showGpsCoordinates === false && request.payload?.settings?.showColorStrip === false) && document.querySelector('.preview-panel img')?.src.startsWith('blob:')"), 'live Card appearance preview');
        assert.equal(await processingRequests(), 0, 'Design edits do not generate outputs.');
        assert.equal(fs.readdirSync(path.join(temporaryRoot, 'jobs')).length, 0, 'Live edits do not create saved jobs.');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources').length"), 1, 'Style changes reuse the staged original.');

        // A tool switch keeps one remote preview active and resumes the current tool afterward.
        await evaluate(`{
            const previousFetch = window.fetch;
            window.holdNextMetadataPreview = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                if (url === '/api/previews/metadata' && window.holdNextMetadataPreview) {
                    window.holdNextMetadataPreview = false;
                    await new Promise(resolve => { window.releaseHeldPreview = resolve; });
                }
                return response;
            };
        }`);
        await click('[data-testid=metadata-style-overlay]');
        await until(() => evaluate("typeof releaseHeldPreview === 'function'"), 'held Metadata preview response');
        const paletteRequestsBeforeSwitch = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length");
        await click('[data-testid=nav-palette]');
        await delay(400);
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length"), paletteRequestsBeforeSwitch, 'A different tool does not start another remote preview while one is active.');
        await evaluate('releaseHeldPreview()');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200 && request.payload?.count === 7)"), 'current Palette request after the active preview finishes');

        // Border geometry is composed in the browser, without issuing a render request.
        await click('[data-testid=nav-border]');
        await until(() => evaluate("!!document.querySelector('[data-testid=border-live-preview]')"), 'local Border preview');
        await setInput('select.field', 'Default');
        await setInput('input[type=range]', 50);
        const tiffPath = path.join(temporaryRoot, 'border-fallback.tiff');
        const tiffResult = spawnSync(process.env.PYTHON || 'python3', ['-c', 'from PIL import Image; import sys; Image.new("RGB", (20, 12), (45, 90, 120)).save(sys.argv[1], format="TIFF")', tiffPath], {
            cwd: projectRoot, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8',
        });
        assert.equal(tiffResult.status, 0, tiffResult.stderr || 'Could not create TIFF fixture.');
        await setFiles([tiffPath]);
        await until(() => evaluate("!!document.querySelector('button[aria-label=\"Select border-fallback.tiff\"]')"), 'browser-unsupported TIFF in Border intake');
        await evaluate("document.querySelector('button[aria-label=\"Select border-fallback.tiff\"]').click()");
        // Force the browser-owned URL to fail as well, so this regression stays
        // deterministic on browsers that have recently added TIFF decoding.
        await until(() => evaluate("document.querySelector('[data-testid=border-live-preview] img')?.alt.includes('border-fallback.tiff')"), 'selected TIFF Border image element');
        await delay(100);
        const tiffFallbackAlreadyStarted = await evaluate("toolkitRequests.some(request => request.url === '/api/preview-sources' && (request.response?.original_filename === 'border-fallback.tiff' || request.form?.image?.name === 'border-fallback.tiff'))");
        if (!tiffFallbackAlreadyStarted) {
            await evaluate(`(() => {
                const image = document.querySelector('[data-testid=border-live-preview] img');
                image.src = 'blob:unsupported-tiff-fixture';
                image.dispatchEvent(new Event('error'));
            })()`);
        }
        await delay(500);
        let tiffSourceId = await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.response?.original_filename === 'border-fallback.tiff').at(-1)?.response?.source_id || ''");
        if (!tiffSourceId) {
            const tiffDiagnostic = await evaluate(`({
                selected: document.querySelector('button[aria-label="Select border-fallback.tiff"]')?.className || '',
                imageSrc: document.querySelector('[data-testid=border-live-preview] img')?.src || '',
                outputSize: document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') || '',
                requests: toolkitRequests.filter(request => request.url.includes('preview-sources')).map(request => ({ url: request.url, name: request.response?.original_filename, status: request.status }))
            })`);
            throw new Error('TIFF fallback did not register a staged source: ' + JSON.stringify(tiffDiagnostic));
        }
        await delay(400);
        const tiffView = await evaluate(`({
            outputSize: document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') || '',
            imageSrc: document.querySelector('[data-testid=border-live-preview] img')?.src || '',
            naturalWidth: document.querySelector('[data-testid=border-live-preview] img')?.naturalWidth || 0,
            naturalHeight: document.querySelector('[data-testid=border-live-preview] img')?.naturalHeight || 0,
            expectedSource: '${tiffSourceId}',
            sources: toolkitRequests.filter(request => request.url === '/api/preview-sources').map(request => request.response)
        })`);
        if (tiffView.outputSize !== '30x18' || !tiffView.imageSrc.includes(`/api/preview-sources/${tiffSourceId}/display`) || tiffView.naturalWidth !== 20) {
            throw new Error('TIFF server display preview mismatch: ' + JSON.stringify(tiffView));
        }
        await setInput('input[type=range]', 25);
        await until(() => evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') === '23x14'"), 'local TIFF Border adjustment');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.response?.original_filename === 'border-fallback.tiff').length"), 1, 'Border dragging reuses the staged TIFF display.');
        await evaluate("document.querySelector('button[aria-label=\"Select tiny.png\"]').click()");
        await until(() => evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') === '20x15'"), 'return to the PNG geometry fixture');
        await evaluate("document.querySelector('button[aria-label=\"Remove border-fallback.tiff\"]').click()");
        await until(() => evaluate("!document.querySelector('button[aria-label=\"Select border-fallback.tiff\"]')"), 'remove the temporary TIFF fixture');
        const requestsBeforeBorder = await evaluate('toolkitRequests.length');
        await setInput('select.field', 'Default');
        await setInput('input[type=range]', 50);
        await until(() => evaluate("document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') === '25x19'"), 'updated Border geometry');
        assert.equal(await evaluate("document.querySelector('[data-testid=border-live-preview]').getAttribute('data-photo-bounds')"), '4,3,17,13');
        const borderTiming = JSON.parse(await evaluate(`(async () => {
            const slider = document.querySelector('input[type=range]');
            const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(slider), 'value').set;
            const samples = [];
            slider.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 1 }));
            for (let index = 0; index < 20; index++) {
                const start = performance.now();
                setter.call(slider, String(Math.round(index * 50 / 19)));
                slider.dispatchEvent(new Event('input', { bubbles: true }));
                slider.dispatchEvent(new Event('change', { bubbles: true }));
                await new Promise(requestAnimationFrame);
                if (!document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-photo-bounds')) throw Error('Border geometry did not update.');
                samples.push(performance.now() - start);
            }
            slider.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 1 }));
            samples.sort((a, b) => a - b);
            return JSON.stringify({ p95: samples[Math.ceil(samples.length * 0.95) - 1], samples, final: document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') });
        })()`));
        borderDragP95Ms = borderTiming.p95;
        assert.equal(borderTiming.final, '25x19');
        if (process.env.LIVE_PREVIEW_EXPIRED_SOURCE_ONLY !== '1')
            assert(borderDragP95Ms <= 32, `Border input-to-frame p95 was ${borderDragP95Ms.toFixed(1)} ms. Samples: ${JSON.stringify(borderTiming.samples)}`);
        for (const [ratio, size, dimensions, bounds] of [
            ['4:5', 50, '23x29', '3,8,17,13'],
            ['1:1', 50, '23x23', '3,5,17,13'],
            ['2:3', 25, '19x28', '1,7,17,13'],
        ]) {
            await setInput('select.field', ratio);
            await setInput('input[type=range]', size);
            await until(() => evaluate(`document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-output-size') === '${dimensions}' && document.querySelector('[data-testid=border-live-preview]')?.getAttribute('data-photo-bounds') === '${bounds}'`), `Border ${ratio} geometry`);
        }
        await setInput('select.field', 'Default');
        await setInput('input[type=range]', 50);
        assert.equal(await evaluate('toolkitRequests.length'), requestsBeforeBorder, 'Border dragging makes no preview or processing requests.');
        const tinyStagedId = await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.response?.original_filename === 'tiny.png').at(-1)?.response?.source_id || ''");
        assert(tinyStagedId, 'The Border source was already staged in Metadata.');
        await click('[data-testid=generate-selected]');
        const borderJobRequest = await until(() => evaluate("toolkitRequests.filter(request => request.url === '/white-border').at(-1)?.done ? toolkitRequests.filter(request => request.url === '/white-border').at(-1) : ''"), 'Border Generate from the staged source');
        assert.equal(borderJobRequest.status, 202, JSON.stringify(borderJobRequest.response));
        assert.equal(borderJobRequest.form.images, undefined, 'Border Generate does not re-upload an already staged source.');
        const borderPayload = JSON.parse(borderJobRequest.form.payload);
        assert.deepEqual(borderPayload.sourceIds, [tinyStagedId]);
        await until(async () => (await (await fetch(origin + '/api/jobs/' + borderJobRequest.response.id)).json()).status === 'succeeded', 'staged Border job completion');
        if (process.env.LIVE_PREVIEW_T7_ONLY === '1') {
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log('Passed Border T7: unsupported TIFF used a staged PNG display; 20-value drag remained local; Generate reused the previously staged source without a file upload.');
            return;
        }
        await click('[data-testid=nav-metadata]');

        // A second source owns an independent design; switching sources retains both drafts.
        const secondPath = path.join(temporaryRoot, 'second.png');
        fs.writeFileSync(secondPath, pngFixture());
        await setFiles([secondPath]);
        await until(() => evaluate("!!document.querySelector('button[aria-label=\"Select second.png\"]')"), 'second metadata source');
        await click('button[title="Next image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'second'"), 'second image selection');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/preview-sources' && request.response?.original_filename === 'second.png') && toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'second')"), 'selected-only source preparation for the second image');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-style-original]').getAttribute('aria-pressed')"), 'true');
        await evaluate(`{
            const previousFetch = window.fetch;
            window.holdLateMetadataSuccess = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                let payload = null;
                if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                if (url === '/api/previews/metadata' && payload?.settings?.photoName === 'second' && payload?.settings?.overlayStyle === 'film' && window.holdLateMetadataSuccess) {
                    window.holdLateMetadataSuccess = false;
                    await new Promise(resolve => { window.releaseLateMetadataSuccess = resolve; });
                }
                return response;
            };
        }`);
        await click('[data-testid=metadata-style-film]');
        await until(() => evaluate("typeof releaseLateMetadataSuccess === 'function'"), 'held second-image Metadata success');
        await setInput('[data-testid=metadata-theme]', 'slate-dark');
        await click('[data-testid=metadata-show-colors]');
        await setText('[data-testid=latitude]', '0');
        await setText('[data-testid=longitude]', '0');
        await click('button[title="Previous image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'tiny'"), 'first image selection');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-style-overlay]').getAttribute('aria-pressed')"), 'true');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-theme]').value"), 'slate-dark');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-show-gps]').checked"), false);
        const firstImagePreviewUrl = await evaluate("document.querySelector('.preview-panel img')?.src");
        await evaluate('releaseLateMetadataSuccess()');
        await delay(250);
        assert.equal(await evaluate("document.querySelector('.preview-panel img')?.src"), firstImagePreviewUrl, 'A late success from the other image cannot replace the current preview.');

        await click('button[title="Next image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'second'"), 'return to the second image');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'second' && request.payload?.settings?.showColorStrip === false)"), 'latest second-image preview');
        await evaluate(`{
            const previousFetch = window.fetch;
            window.failLateMetadataPreview = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                let payload = null;
                if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                if (url === '/api/previews/metadata' && payload?.settings?.photoName === 'second' && payload?.settings?.themeTone === 'linen-light' && window.failLateMetadataPreview) {
                    window.failLateMetadataPreview = false;
                    await new Promise(resolve => { window.releaseLateMetadataError = resolve; });
                    throw new Error('controlled obsolete preview failure');
                }
                return response;
            };
        }`);
        await setInput('[data-testid=metadata-theme]', 'linen-light');
        await until(() => evaluate("typeof releaseLateMetadataError === 'function'"), 'held second-image Metadata failure');
        await click('button[title="Previous image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'tiny'"), 'return to first image before late failure');
        const previewBeforeLateFailure = await evaluate("document.querySelector('.preview-panel img')?.src");
        await evaluate('releaseLateMetadataError()');
        await delay(250);
        assert.equal(await evaluate("document.querySelector('.preview-panel img')?.src"), previewBeforeLateFailure, 'A late failure from the other image cannot disturb the current preview.');
        await click('button[title="Next image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'second'"), 'second image after obsolete failure');
        await setInput('[data-testid=metadata-theme]', 'slate-dark');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-theme]').value === 'slate-dark'"), 'restore second-image appearance');
        await click('button[title="Previous image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'tiny'"), 'first image after restoring the second draft');

        await click('[data-testid=metadata-reset]');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-style-original]').getAttribute('aria-pressed')"), 'true');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-theme]').value"), 'linen-light');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-show-gps]').checked && document.querySelector('[data-testid=metadata-show-colors]').checked"), true);
        const previewRequestCountBeforeCoordinates = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata').length");
        await setText('[data-testid=latitude]', '0');
        await setText('[data-testid=longitude]', '0');
        await until(() => evaluate(`toolkitRequests.slice(${previewRequestCountBeforeCoordinates}).some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'tiny' && request.payload?.settings?.latitude === '0' && request.payload?.settings?.longitude === '0')`), 'latest coordinate preview before expiry check');
        const registrationCountBeforeExpiry = await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources').length");
        const currentPreview = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.photoName === 'tiny' && request.payload?.settings?.latitude === '0' && request.payload?.settings?.longitude === '0').map(request => ({ sourceId: request.payload.source_id, settings: request.payload.settings })).at(-1)");
        assert(currentPreview, 'A completed preview exists for the committed zero coordinates.');
        const expiredSourceId = currentPreview.sourceId;
        const releaseStatus = await evaluate(`fetch('/api/preview-sources/${expiredSourceId}', { method: 'DELETE' }).then(response => response.status)`);
        assert.equal(releaseStatus, 204, 'The staged source is fully released before exercising expiry recovery.');
        const releasedDisplayStatus = await evaluate(`fetch('/api/preview-sources/${expiredSourceId}/display').then(response => response.status)`);
        assert.equal(releasedDisplayStatus, 404, 'The staged preview asset is no longer available after release.');
        await until(() => evaluate("!!document.querySelector('[data-testid=generate-selected]') && !document.querySelector('[data-testid=generate-selected]').disabled"), 'Generate enabled after the previous Border job completes');
        await click('[data-testid=generate-selected]');
        let jobId = await until(() => evaluate("window.toolkitRequests.find(request => request.url === '/process-image' && request.response?.id)?.response.id || ''"), 'metadata job creation');
        const metadataSubmissionTrace = await evaluate("toolkitRequests.filter(request => request.url === '/process-image').map(request => ({ status: request.status, form: request.form, response: request.response }))");
        assert.equal(JSON.parse(metadataSubmissionTrace[0].form.payload).sourceId, expiredSourceId, `Generate must submit the source used by the visible preview. Preview: ${JSON.stringify(currentPreview)}; request: ${JSON.stringify(metadataSubmissionTrace[0])}`);
        assert.deepEqual(metadataSubmissionTrace.map(request => request.status), [404, 202], `An expired staged source is re-registered once before submission. Requests: ${JSON.stringify(metadataSubmissionTrace)}`);
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources').length"), registrationCountBeforeExpiry + 1, 'The original source is re-uploaded only after expiry.');
        if (process.env.LIVE_PREVIEW_EXPIRED_SOURCE_ONLY === '1') {
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log('Passed staged-source expiry Generate recovery after confirming deletion: one 404, one re-registration, one 202 job.');
            return;
        }
        await until(() => evaluate(`document.querySelector('.preview-panel img')?.getAttribute('src')?.includes('/static/uploads/jobs/${jobId}/preview_') || false`), 'backend-generated tiny image preview');
        assert.equal(await evaluate("document.querySelector('.preview-panel img').getAttribute('src').startsWith('/static/uploads/jobs/')"), true, 'The preview comes from the backend artifact.');
        await until(() => evaluate("!!document.querySelector('[data-testid=job-zip]') && !document.querySelector('[data-testid=job-zip]').disabled"), 'current job ZIP download');
        const firstJobId = jobId;
        const initialProcessingCount = await processingRequests();
        for (const style of ['card', 'overlay', 'film']) {
            await click(`[data-testid=metadata-style-${style}]`);
            assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true, 'Style changes mark the existing artifact stale.');
        }
        await click('[data-testid=metadata-style-original]');
        assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), false, 'Returning to the generated settings clears staleness.');
        await setInput('[data-testid=metadata-theme]', 'slate-dark');
        assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true);
        await setInput('[data-testid=metadata-theme]', 'linen-light');
        for (const toggle of ['metadata-show-gps', 'metadata-show-colors']) {
            await click(`[data-testid=${toggle}]`);
            assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true);
            await click(`[data-testid=${toggle}]`);
            assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), false);
        }
        assert.equal(await processingRequests(), initialProcessingCount);

        // Hold a submitted response so a draft edit happens while generation is pending.
        await evaluate(`{
            const previousFetch = window.fetch;
            window.holdMetadataResponse = true;
            window.fetch = async (input, init) => {
                let response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                if (url === '/process-image' && window.holdMetadataResponse) {
                    window.holdMetadataResponse = false;
                    await new Promise(resolve => { window.releaseMetadataResponse = resolve; });
                }
                return response;
            };
        }`);
        await click('[data-testid=metadata-style-card]');
        await click('[data-testid=metadata-show-colors]');
        await click('[data-testid=generate-selected]');
        await until(() => evaluate("typeof releaseMetadataResponse === 'function'"), 'held metadata response');
        const cardJobId = await evaluate("toolkitRequests.filter(request => request.url === '/process-image').at(-1).response.id");
        const submittedCardPayload = await evaluate("JSON.parse(toolkitRequests.filter(request => request.url === '/process-image').at(-1).form.payload)");
        await setInput('[data-testid=metadata-title]', 'Latest title');
        await click('[data-testid=metadata-style-overlay]');
        await evaluate('releaseMetadataResponse()');
        await until(() => evaluate("document.querySelector('.preview-panel img')?.src.startsWith('blob:') && !document.querySelector('[data-testid=generate-selected]').disabled"), 'latest Overlay draft after submitted Card job');
        assert.equal(submittedCardPayload.photoName, 'tiny', 'Generate keeps the submitted title snapshot.');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-title]').value"), 'Latest title', 'The workspace keeps the newer title edit.');
        const submittedCardJob = await (await fetch(origin + '/api/jobs/' + cardJobId)).json();
        assert.equal(submittedCardJob.status, 'succeeded');
        assert.equal(submittedCardJob.outputs[0].metadata_options.overlayStyle, 'card');
        assert.equal(await evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true);
        assert(await evaluate("document.body.innerText.includes('Generated result · Card')"), 'Result labels use the submitted style.');
        await click('[data-testid=generate-selected]');
        await until(() => evaluate("!document.querySelector('[data-testid=generate-selected]').disabled && !document.querySelector('[data-testid=generated-download]').disabled && document.body.innerText.includes('Generated result · Overlay')"), 'regenerated Overlay result');

        // Same-name sources have distinct IDs. Hold both preview responses so
        // the first image's late success can be proven not to create a preview
        // URL or replace the currently selected image.
        await click('button[aria-label="Select tiny.png"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'Latest title'"), 'primary image before same-name race');
        await evaluate(`{
            window.fetchBeforeSameNameRace = window.fetch;
            const previousFetch = window.fetch;
            window.previewBlobTypes = [];
            window.nativeCreatePreviewUrl = URL.createObjectURL.bind(URL);
            URL.createObjectURL = blob => { if (blob instanceof Blob) window.previewBlobTypes.push(blob.type); return window.nativeCreatePreviewUrl(blob); };
            window.holdSameNameOld = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                let payload = null;
                if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                if (url === '/api/previews/metadata' && payload?.settings?.photoName === 'Same-name old response' && window.holdSameNameOld) {
                    window.holdSameNameOld = false;
                    await new Promise(resolve => { window.releaseSameNameOld = resolve; });
                }
                return response;
            };
        }`);
        await setInput('[data-testid=metadata-title]', 'Same-name old response');
        await until(() => evaluate("typeof window.releaseSameNameOld === 'function'"), 'held response from the first same-name source');
        const oldSameNameSourceId = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata' && request.payload?.settings?.photoName === 'Same-name old response').at(-1).payload.source_id");
        const sameNamePath = path.join(temporaryRoot, 'same-name', 'tiny.png');
        fs.mkdirSync(path.dirname(sameNamePath), { recursive: true });
        fs.writeFileSync(sameNamePath, pngFixture());
        await evaluate(`{
            const previousFetch = window.fetch;
            window.holdSameNameCurrent = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                let payload = null;
                if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                if (url === '/api/previews/metadata' && payload?.settings?.photoName === 'tiny' && payload?.source_id !== '${oldSameNameSourceId}' && window.holdSameNameCurrent) {
                    window.holdSameNameCurrent = false;
                    await new Promise(resolve => { window.releaseSameNameCurrent = resolve; });
                }
                return response;
            };
        }`);
        await setFiles([sameNamePath]);
        await until(() => evaluate("document.querySelectorAll('button[aria-label=\"Select tiny.png\"]').length === 2"), 'second file with the same name');
        await evaluate("document.querySelectorAll('button[aria-label=\"Select tiny.png\"]')[1].click()");
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'tiny'"), 'selection of the second same-name source');
        const jpegUrlsBeforeLateOldResponse = await evaluate("previewBlobTypes.filter(type => type === 'image/jpeg').length");
        const currentImageBeforeLateOldResponse = await evaluate("document.querySelector('.preview-panel img')?.src");
        await evaluate('window.releaseSameNameOld()');
        await until(() => evaluate("typeof window.releaseSameNameCurrent === 'function'"), 'held response from the current same-name source');
        const currentSameNamePreview = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata' && request.payload?.settings?.photoName === 'tiny').at(-1)");
        const currentSameNameSourceId = currentSameNamePreview.payload.source_id;
        assert.notEqual(currentSameNameSourceId, oldSameNameSourceId, 'Same-named photos do not share a staged source ID.');
        await delay(100);
        assert.equal(await evaluate("document.querySelector('.preview-panel img')?.src"), currentImageBeforeLateOldResponse, 'The prior source cannot replace the selected same-name image.');
        assert.equal(await evaluate("previewBlobTypes.filter(type => type === 'image/jpeg').length"), jpegUrlsBeforeLateOldResponse, 'A late response for the first source is discarded.');
        await evaluate('window.releaseSameNameCurrent()');
        await until(() => evaluate(`document.querySelector('.preview-panel img')?.src.startsWith('blob:') && toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.source_id === '${currentSameNameSourceId}')`), 'current same-name preview');
        await evaluate('window.fetch = window.fetchBeforeSameNameRace');

        // Reset invalidates a pending edited preview and restores the shared defaults.
        await evaluate(`{
            const previousFetch = window.fetch;
            window.holdResetResponse = true;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                let payload = null;
                if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                if (url === '/api/previews/metadata' && payload?.source_id === '${currentSameNameSourceId}' && payload?.settings?.photoName === 'Draft before reset' && window.holdResetResponse) {
                    window.holdResetResponse = false;
                    await new Promise(resolve => { window.releaseResetResponse = resolve; });
                }
                return response;
            };
        }`);
        await setInput('[data-testid=metadata-title]', 'Draft before reset');
        await until(() => evaluate("typeof window.releaseResetResponse === 'function'"), 'held preview before Reset');
        await click('[data-testid=metadata-reset]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'tiny' && document.querySelector('[data-testid=metadata-style-original]').getAttribute('aria-pressed') === 'true'"), 'Reset defaults while a preview is pending');
        const resetPreviewUrl = await evaluate("document.querySelector('.preview-panel img')?.src");
        await evaluate('window.releaseResetResponse()');
        await delay(150);
        assert.equal(await evaluate("document.querySelector('.preview-panel img')?.src"), resetPreviewUrl, 'The pre-reset response cannot replace the reset design.');
        await evaluate('window.fetch = window.fetchBeforeSameNameRace');

        // Removing a source releases its session-scoped server file and browser URL.
        const duplicateLocalUrl = await evaluate("document.querySelectorAll('button[aria-label=\"Select tiny.png\"] img')[1]?.src || ''");
        assert(duplicateLocalUrl.startsWith('blob:'), 'The same-name image has a retained local URL.');
        await evaluate(`{
            window.nativeRevokePreviewUrl = URL.revokeObjectURL.bind(URL);
            window.revokedPreviewUrls = [];
            URL.revokeObjectURL = url => { window.revokedPreviewUrls.push(url); return window.nativeRevokePreviewUrl(url); };
        }`);
        const duplicateSourceIdToRemove = currentSameNameSourceId;
        await evaluate("document.querySelectorAll('button[aria-label=\"Remove tiny.png\"]')[1].click()");
        await until(() => evaluate(`document.querySelectorAll('button[aria-label=\"Select tiny.png\"]').length === 1 && toolkitRequests.some(request => request.url === '/api/preview-sources/${duplicateSourceIdToRemove}' && request.status === 204)`), 'same-name source removal and release');
        assert(await evaluate(`revokedPreviewUrls.includes('${duplicateLocalUrl}')`), 'Removing the source revokes its browser URL.');
        await evaluate('URL.revokeObjectURL = window.nativeRevokePreviewUrl');

        // A stale capacity retry is cancelled when selection changes.
        await evaluate(`{
            const previousFetch = window.fetch;
            window.syntheticMetadataCapacityResponse = false;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                let payload = null;
                if (typeof init?.body === 'string') { try { payload = JSON.parse(init.body); } catch {} }
                if (url === '/api/previews/metadata' && payload?.settings?.photoName === 'Capacity stale draft' && !window.syntheticMetadataCapacityResponse) {
                    window.syntheticMetadataCapacityResponse = true;
                    return new Response(JSON.stringify({ error: 'Preview capacity is busy.' }), { status: 429, headers: { 'Content-Type': 'application/json', 'Retry-After': '1' } });
                }
                return response;
            };
        }`);
        await setInput('[data-testid=metadata-title]', 'Capacity stale draft');
        await until(() => evaluate("window.syntheticMetadataCapacityResponse"), 'controlled Metadata capacity response');
        // Use the filmstrip arrow here: hovering a thumbnail exposes its
        // remove button over the same hit target in the narrow viewport.
        await click('button[title="Next image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'second'"), 'switch away from a capacity response');
        await delay(1200);
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/metadata' && request.payload?.settings?.photoName === 'Capacity stale draft').length"), 1, 'A stale capacity response is not retried for an unselected image.');
        await evaluate('window.fetch = window.fetchBeforeSameNameRace');
        await click('button[title="Previous image"]');
        await until(() => evaluate("document.querySelector('[data-testid=metadata-title]').value === 'Capacity stale draft'"), 'return to the primary image after race checks');

        if (process.env.LIVE_PREVIEW_T3_ONLY === '1') {
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log('Passed Metadata source-switch, same-name, reset, removal, URL-release, stale-capacity-retry, and edit-during-Generate race checks.');
            return;
        }

        // Address lookups start on commit and an old response cannot replace
        // coordinates after the user commits a newer address.
        await setInput('[data-testid=latitude]', '');
        await setInput('[data-testid=longitude]', '');
        await evaluate(`{
            const previousFetch = window.fetch;
            window.addressLookupRequests = [];
            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;
                if (url === '/api/location/resolve') {
                    const payload = JSON.parse(init.body);
                    window.addressLookupRequests.push(payload.address);
                    if (payload.address === 'Old Place') {
                        await new Promise(resolve => { window.releaseOldAddressLookup = resolve; });
                        return new Response(JSON.stringify({ latitude: 1, longitude: 2 }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                    }
                    if (payload.address === 'New Place') {
                        return new Response(JSON.stringify({ latitude: 20, longitude: 30 }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                    }
                    if (payload.address === 'Third Place') {
                        return new Response(JSON.stringify({ latitude: 40, longitude: 50 }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                    }
                }
                return previousFetch(input, init);
            };
        }`);
        await click('[data-testid=metadata-address]');
        await setInput('[data-testid=metadata-address]', 'Old Place');
        await click('[data-testid=metadata-title]');
        await until(() => evaluate("typeof window.releaseOldAddressLookup === 'function'"), 'held committed-address lookup');
        await click('[data-testid=metadata-address]');
        await setInput('[data-testid=metadata-address]', 'New Place');
        assert.equal(await evaluate("document.querySelector('[data-testid=metadata-address]').value"), 'New Place');
        await rpc('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter' });
        await rpc('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter' });
        await until(() => evaluate("addressLookupRequests.includes('New Place')"), 'new committed-address request');
        await delay(100);
        const newAddressState = await evaluate(`({
            requests: addressLookupRequests,
            address: document.querySelector('[data-testid=metadata-address]').value,
            latitude: document.querySelector('[data-testid=latitude]').value,
            longitude: document.querySelector('[data-testid=longitude]').value,
            status: document.querySelector('[data-testid=metadata-location-status]')?.innerText || ''
        })`);
        assert.deepEqual([newAddressState.address, newAddressState.latitude, newAddressState.longitude], ['New Place', '20', '30'], JSON.stringify(newAddressState));
        await evaluate('window.releaseOldAddressLookup()');
        await delay(150);
        assert.deepEqual(await evaluate("({ address: document.querySelector('[data-testid=metadata-address]').value, latitude: document.querySelector('[data-testid=latitude]').value, longitude: document.querySelector('[data-testid=longitude]').value })"), { address: 'New Place', latitude: '20', longitude: '30' }, 'An older geocoder response cannot overwrite the newer address draft.');
        assert.deepEqual(await evaluate('addressLookupRequests'), ['Old Place', 'New Place']);
        await click('[data-testid=metadata-address]');
        await setInput('[data-testid=metadata-address]', 'Third Place');
        assert.deepEqual(await evaluate("[document.querySelector('[data-testid=latitude]').value, document.querySelector('[data-testid=longitude]').value]"), ['', ''], 'Changing a previously resolved address clears coordinates derived from its old value.');
        await rpc('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter' });
        await rpc('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter' });
        await until(() => evaluate("document.querySelector('[data-testid=latitude]').value === '40' && document.querySelector('[data-testid=longitude]').value === '50'"), 'coordinates for the replacement address');
        assert.deepEqual(await evaluate('addressLookupRequests'), ['Old Place', 'New Place', 'Third Place']);
        await evaluate('window.fetch = window.fetchBeforeSameNameRace');

        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.address === 'Third Place' && request.payload?.settings?.latitude === '40' && document.querySelector('.preview-panel img')?.src.startsWith('blob:') && !document.body.innerText.includes('Updating live preview…'))"), 'settled Metadata preview before typing timing');
        metadataTypingMs = await evaluate(`(async () => {
            const input = document.querySelector('[data-testid=metadata-title]');
            const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set;
            const previousUrl = document.querySelector('.preview-panel img')?.src || '';
            const title = 'T10 preview latency';
            const started = performance.now();
            setter.call(input, title);
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
            return await new Promise((resolve, reject) => {
                const deadline = performance.now() + 15000;
                const poll = () => {
                    const request = toolkitRequests.findLast(entry => entry.url === '/api/previews/metadata' && entry.payload?.settings?.photoName === title && entry.done && entry.status === 200);
                    const image = document.querySelector('.preview-panel img');
                    if (request && image?.src.startsWith('blob:') && image.src !== previousUrl && !document.body.innerText.includes('Updating live preview…')) {
                        requestAnimationFrame(() => resolve(performance.now() - started));
                    } else if (performance.now() >= deadline) reject(Error('Timed out waiting for the title preview to paint.'));
                    else setTimeout(poll, 5);
                };
                poll();
            });
        })()`);

        // Generate a real mixed-style batch and inspect the persisted settings.
        await evaluate("document.querySelector('[data-testid=metadata-style-card]').click()");
        await until(() => evaluate("document.querySelector('[data-testid=metadata-style-card]').getAttribute('aria-pressed') === 'true'"), 'Card selection after address lookup');
        await click('[data-testid=generate-all]');
        jobId = await until(() => evaluate("toolkitRequests.find(request => request.url === '/process-images' && request.response?.id)?.response.id || ''"), 'mixed-style batch creation');
        await until(() => evaluate(`document.querySelector('.preview-panel img')?.getAttribute('src')?.includes('/${jobId}/') && !document.querySelector('[data-testid=job-zip]').disabled`), 'mixed-style batch completion');
        const mixed = await (await fetch(origin + '/api/jobs/' + jobId)).json();
        assert.deepEqual(mixed.outputs.map(output => output.metadata_options.overlayStyle), ['card', 'film']);
        assert.deepEqual(mixed.outputs.map(output => output.metadata_options.themeTone), ['linen-light', 'slate-dark']);
        const mixedPayload = await evaluate("JSON.parse(toolkitRequests.find(request => request.url === '/process-images').form.payload)");
        assert.deepEqual(mixed.outputs.map(output => output.client_image_id), mixedPayload.images.map(image => image.clientImageId));
        assert.equal(mixedPayload.images[0].address, 'Third Place');
        assert.equal(mixedPayload.images[0].latitude, '40');
        assert.equal(mixedPayload.images[0].longitude, '50', 'Generate reuses the committed address lookup coordinates.');
        assert(mixed.outputs.every(output => output.metadata_options.showColorStrip === false));
        assert.notEqual(jobId, firstJobId);
        if (process.env.LIVE_PREVIEW_T5_ONLY === '1') {
            assert.equal(mixed.status, 'succeeded', mixed.error);
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log(`Passed Metadata address commit, stale-geocoder response, and Generate coordinate-reuse checks; title typing-to-paint ${metadataTypingMs.toFixed(1)} ms.`);
            return;
        }

        // Verify that workspace downloads target the completed job artifact
        // routes and that the ZIP contains exactly the batch outputs.
        await evaluate(`{
            window.workspaceDownloadCaptures = [];
            window.workspaceNativeAnchorClick = HTMLAnchorElement.prototype.click;
            HTMLAnchorElement.prototype.click = function() {
                window.workspaceDownloadCaptures.push({ href: this.href, filename: this.download });
            };
        }`);
        await click('[data-testid=generated-download]');
        const individualDownloadLink = await evaluate('window.workspaceDownloadCaptures.at(-1)');
        assert(individualDownloadLink.href.includes(`/download/${jobId}/`), 'The individual download points at the saved job artifact.');
        const individualDownload = await fetch(individualDownloadLink.href);
        assert.equal(individualDownload.status, 200);
        assert(individualDownload.headers.get('content-type')?.startsWith('image/'));
        assert((await individualDownload.arrayBuffer()).byteLength > 0);
        await click('[data-testid=job-zip]');
        const zipDownloadLink = await evaluate('window.workspaceDownloadCaptures.at(-1)');
        assert.equal(zipDownloadLink.href, `${origin}/download-all/${jobId}`);
        const zipResponse = await fetch(zipDownloadLink.href);
        assert.equal(zipResponse.status, 200);
        assert.equal(zipResponse.headers.get('content-type'), 'application/zip');
        const zipBytes = Buffer.from(await zipResponse.arrayBuffer());
        assert.deepEqual([...zipBytes.subarray(0, 2)], [0x50, 0x4b], 'The ZIP response has a valid local-file header.');
        const zipPath = path.join(temporaryRoot, 'mixed-metadata.zip');
        fs.writeFileSync(zipPath, zipBytes);
        const zipListing = spawnSync(process.env.PYTHON || 'python3', ['-c', 'import json,sys,zipfile; print(json.dumps(sorted(zipfile.ZipFile(sys.argv[1]).namelist())))', zipPath], {
            cwd: projectRoot,
            env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
            encoding: 'utf8',
        });
        assert.equal(zipListing.status, 0, zipListing.stderr || 'Unable to inspect the downloaded ZIP.');
        assert.deepEqual(JSON.parse(zipListing.stdout), mixed.outputs.map(output => output.output_filename).sort(), 'The workspace ZIP contains every completed output exactly once.');
        await evaluate('HTMLAnchorElement.prototype.click = window.workspaceNativeAnchorClick');

        // The print inspector chunk and its WebGL canvas should not be created
        // until the user opens the 3D view.
        const inspectorChunkBefore = await evaluate("performance.getEntriesByType('resource').filter(entry => entry.name.includes('ThreeToolInspector')).length");
        assert.equal(inspectorChunkBefore, 0, 'The 3D inspector chunk has not loaded before opening print view.');
        await click('button[title="3D print view"]');
        await until(() => evaluate("performance.getEntriesByType('resource').some(entry => entry.name.includes('ThreeToolInspector')) && !!document.querySelector('.fixed.inset-0 canvas') && document.body.innerText.includes('Drag to rotate')"), 'lazy 3D texture and print inspector');
        await evaluate("document.querySelector('.fixed.inset-0 > button')?.click()");
        await until(() => evaluate("!document.querySelector('.fixed.inset-0 canvas')"), 'close 3D print view');

        // Palette previews settle to one exact count and Generate reuses it.
        await click('[data-testid=nav-palette]');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200 && request.payload?.count === 7) && !!document.querySelector('[data-testid=palette-live-preview]')"), 'live Palette preview');
        assert.equal(await evaluate("document.body.innerText.includes('Generate to create a preview')"), false, 'Palette does not show the old Generate placeholder while live swatches are visible.');

        // Use a representative prepared raster with many unique RGB values so
        // the 32-color check measures real clustering work, not a tiny image's
        // early return for fewer distinct colors.
        const paletteFixturePath = path.join(temporaryRoot, 'palette-fixture.png');
        fs.writeFileSync(paletteFixturePath, highColorPngFixture());
        await setFiles([paletteFixturePath]);
        await until(() => evaluate("!!document.querySelector('button[aria-label=\"Select palette-fixture.png\"]')"), 'high-color Palette fixture in the workspace');
        await evaluate("document.querySelector('button[aria-label=\"Select palette-fixture.png\"]').click()");
        const paletteFixtureSourceId = await until(() => evaluate("toolkitRequests.filter(request => request.url === '/api/preview-sources' && request.response?.original_filename === 'palette-fixture.png').at(-1)?.response?.source_id || ''"), 'staged high-color Palette source');
        await until(() => evaluate(`toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200 && request.payload?.source_id === '${paletteFixtureSourceId}' && request.payload?.count === 7) && document.querySelector('[data-testid=palette-live-preview]')?.dataset.previewCount === '7' && document.querySelector('[data-testid=palette-live-preview]')?.children.length === 7`), 'seven-color fit for the high-color fixture');

        await setInput('input[type=range]', 9);
        await until(() => evaluate(`toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200 && request.payload?.source_id === '${paletteFixtureSourceId}' && request.payload?.count === 9) && document.querySelector('[data-testid=palette-live-preview]')?.children.length === 9`), 'settled Palette count');
        const palettePreviewCount = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length");
        await click('[data-testid=palette-generate]');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/palette' && request.form?.num_colors === '9' && request.response?.status === 'succeeded')"), 'Palette export');
        const paletteRequest = await evaluate("toolkitRequests.find(request => request.url === '/api/palette').form");
        assert(paletteRequest.source_id, 'Palette Generate reuses the staged source.');
        assert.equal(paletteRequest.image, undefined, 'Palette Generate does not upload the photo a second time.');
        const paletteJob = await evaluate("toolkitRequests.find(request => request.url === '/api/palette' && request.form?.num_colors === '9').response");
        const exactPalette = await evaluate(`toolkitRequests.filter(request => request.url === '/api/previews/palette' && request.payload?.source_id === '${paletteFixtureSourceId}' && request.payload?.count === 9).at(-1).response.palette`);
        assert.deepEqual(paletteJob.palette, exactPalette, 'The PNG job uses the exact live preview colors.');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length"), palettePreviewCount, 'Generate does not fit the same palette count again.');

        const paletteRequestCountBeforeDrag = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length");
        const paletteMetricsBefore32 = await (await fetch(origin + '/__test__/preview-metrics')).json();
        paletteCold32Ms = await evaluate(`(async () => {
            const slider = document.querySelector('input[type=range]');
            const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(slider), 'value').set;
            const start = performance.now();
            slider.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 1 }));
            for (const value of [10, 14, 20, 26, 32]) {
                setter.call(slider, String(value));
                slider.dispatchEvent(new Event('input', { bubbles: true }));
                slider.dispatchEvent(new Event('change', { bubbles: true }));
            }
            slider.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 1 }));
            return await new Promise((resolve, reject) => {
                const deadline = performance.now() + 15000;
                const poll = () => {
                    const request = toolkitRequests.filter(item => item.url === '/api/previews/palette' && item.payload?.source_id === '${paletteFixtureSourceId}' && item.payload?.count === 32).at(-1);
                    const preview = document.querySelector('[data-testid=palette-live-preview]');
                    if (request?.done && request.status === 200 && preview?.dataset.previewCount === '32' && preview.children.length === 32) {
                        requestAnimationFrame(() => resolve(performance.now() - start));
                    } else if (performance.now() >= deadline) {
                        reject(Error('Timed out waiting for the 32-color fit to paint.'));
                    } else {
                        setTimeout(poll, 8);
                    }
                };
                poll();
            });
        })()`);
        await until(() => evaluate(`toolkitRequests.some(request => request.url === '/api/previews/palette' && request.done && request.status === 200 && request.payload?.source_id === '${paletteFixtureSourceId}' && request.payload?.count === 32)`), 'uncached 32-color Palette preview');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length"), paletteRequestCountBeforeDrag + 1, 'A slider drag submits only the final color count.');
        const palette32Preview = await evaluate(`toolkitRequests.filter(request => request.url === '/api/previews/palette' && request.payload?.source_id === '${paletteFixtureSourceId}' && request.payload?.count === 32).at(-1).response.palette`);
        assert.equal(palette32Preview.length, 32, 'The high-color fixture returns all requested swatches.');
        const paletteMetricsAfter32 = await (await fetch(origin + '/__test__/preview-metrics')).json();
        assert.equal(paletteMetricsAfter32.analysis.palette_fits - paletteMetricsBefore32.analysis.palette_fits, 1, 'No intermediate drag values start extra clustering fits.');
        assert(paletteCold32Ms <= 2500, `Cold 32-color selection-to-paint took ${paletteCold32Ms.toFixed(1)} ms.`);
        const palettePreviewCountBefore32Generate = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length");
        const paletteMetricsBefore32Generate = await (await fetch(origin + '/__test__/preview-metrics')).json();
        await click('[data-testid=palette-generate]');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/palette' && request.form?.num_colors === '32' && request.response?.status === 'succeeded')"), '32-color Palette export');
        const palette32Job = await evaluate("toolkitRequests.filter(request => request.url === '/api/palette' && request.form?.num_colors === '32').at(-1).response");
        assert.deepEqual(palette32Job.palette, palette32Preview, 'The 32-color PNG uses the exact live fit.');
        const palettePreviewCountAfter32 = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length");
        await until(() => evaluate(`document.querySelector('[data-testid=palette-live-preview]')?.dataset.previewCount === '32' && document.querySelector('[data-testid=palette-live-preview]')?.children.length === 32`), '32-color preview after Generate');
        assert.equal(palettePreviewCountAfter32, palettePreviewCountBefore32Generate, 'Generate does not request another 32-color fit.');
        const paletteWarmSevenSamples = await evaluate(`(async () => {
            const slider = document.querySelector('input[type=range]');
            const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(slider), 'value').set;
            const choose = value => new Promise((resolve, reject) => {
                const started = performance.now();
                slider.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 2 }));
                setter.call(slider, String(value));
                slider.dispatchEvent(new Event('input', { bubbles: true }));
                slider.dispatchEvent(new Event('change', { bubbles: true }));
                slider.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerId: 2 }));
                const deadline = performance.now() + 3000;
                const poll = () => {
                    const preview = document.querySelector('[data-testid=palette-live-preview]');
                    if (preview?.dataset.previewCount === String(value) && preview.children.length === value) {
                        requestAnimationFrame(() => resolve(performance.now() - started));
                    } else if (performance.now() >= deadline) reject(Error('Timed out waiting for cached Palette count ' + value));
                    else requestAnimationFrame(poll);
                };
                poll();
            });
            const samples = [];
            for (let index = 0; index < 10; index++) {
                await choose(32);
                samples.push(await choose(7));
            }
            return samples;
        })()`);
        paletteWarmSevenSamples.sort((left, right) => left - right);
        paletteWarmSevenP95Ms = paletteWarmSevenSamples[Math.ceil(paletteWarmSevenSamples.length * 0.95) - 1];
        assert(paletteWarmSevenP95Ms <= 100, `Cached seven-color revisit p95 was ${paletteWarmSevenP95Ms.toFixed(1)} ms.`);
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length"), palettePreviewCountAfter32, 'Warm revisits make no additional preview requests.');
        const paletteMetricsAfter32Generate = await (await fetch(origin + '/__test__/preview-metrics')).json();
        assert.equal(paletteMetricsAfter32Generate.analysis.palette_fits - paletteMetricsBefore32Generate.analysis.palette_fits, 0, '32-color Generate reuses the completed fit.');

        const currentPaletteSourceId = paletteFixtureSourceId;
        await setInput('input[type=range]', 7);
        await until(() => evaluate(`document.querySelector('[data-testid=palette-live-preview]')?.dataset.previewCount === '7' && document.querySelector('[data-testid=palette-live-preview]')?.children.length === 7`), 'warm seven-color Palette preview');
        const palettePreviewCountAfterWarmSeven = await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length");
        const paletteMetricsBeforeSevenGenerate = await (await fetch(origin + '/__test__/preview-metrics')).json();
        await click('[data-testid=palette-generate]');
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/palette' && request.form?.num_colors === '7' && request.response?.status === 'succeeded')"), 'cached seven-color Palette export');
        const palette7Preview = await evaluate(`toolkitRequests.filter(request => request.url === '/api/previews/palette' && request.payload?.source_id === '${currentPaletteSourceId}' && request.payload?.count === 7).at(-1).response.palette`);
        const palette7Job = await evaluate("toolkitRequests.filter(request => request.url === '/api/palette' && request.form?.num_colors === '7').at(-1).response");
        assert.deepEqual(palette7Job.palette, palette7Preview, 'The cached seven-color fit is the PNG palette.');
        assert.equal(await evaluate("toolkitRequests.filter(request => request.url === '/api/previews/palette').length"), palettePreviewCountAfterWarmSeven, 'Seven-color Generate adds no preview request.');
        const paletteMetricsAfterSevenGenerate = await (await fetch(origin + '/__test__/preview-metrics')).json();
        assert.equal(paletteMetricsAfterSevenGenerate.analysis.palette_fits - paletteMetricsBeforeSevenGenerate.analysis.palette_fits, 0, 'Seven-color Generate reuses the completed fit.');

        const paletteSourceObjectUrl = await evaluate("document.querySelector('button[aria-label=\"Select palette-fixture.png\"] img')?.src || ''");
        await evaluate("[...document.querySelectorAll('button')].find(button => button.textContent.includes('Compare original'))?.click()");
        await until(() => evaluate(`!document.querySelector('[data-testid=palette-live-preview]') && document.querySelector('.preview-panel img')?.src === ${JSON.stringify(paletteSourceObjectUrl)}`), 'Palette Compare Original shows the upload');
        await evaluate("[...document.querySelectorAll('button')].find(button => button.textContent.includes('Show generated'))?.click()");
        await until(() => evaluate("document.querySelector('[data-testid=palette-live-preview]')?.children.length === 7"), 'Palette generated swatches return after comparison');
        assert.equal(await evaluate("document.querySelector('[data-testid=palette-live-preview]').style.aspectRatio"), '7 / 1', 'Palette swatches keep the one-row ratio of the exported strip.');
        assert.equal(await evaluate("getComputedStyle(document.querySelector('[data-testid=palette-live-preview]')).gridTemplateColumns.split(' ').length"), 7, 'All seven swatches stay on one row.');

        await click('[data-testid=nav-qrcode]');
        await until(() => evaluate("!!document.querySelector('[data-testid=qr-reference]')"), 'QR reference selector');
        const qrReferenceClientId = await evaluate("Array.from(document.querySelector('[data-testid=qr-reference]').options).find(option => option.textContent.includes('palette-fixture.png'))?.value || ''");
        assert(qrReferenceClientId, 'QR reference options include the high-color Palette source.');
        const paletteMetricsBeforeQrReference = await (await fetch(origin + '/__test__/preview-metrics')).json();
        await setInput('[data-testid=qr-reference]', qrReferenceClientId);
        await until(() => evaluate("toolkitRequests.some(request => request.url === '/api/qr-code' && request.response && request.form?.reference_source_id)"), 'staged QR reference preview');
        const referenceQrRequest = await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').at(-1)");
        assert.equal(referenceQrRequest.form.reference_image, undefined, 'A staged QR reference is not uploaded again.');
        assert.equal(referenceQrRequest.form.reference_source_id, paletteFixtureSourceId, 'QR references the staged high-color photo.');
        const expectedReferencePalette = await evaluate(`toolkitRequests.filter(request => request.url === '/api/previews/palette' && request.payload?.source_id === '${paletteFixtureSourceId}' && request.payload?.count === 7).at(-1).response.palette.map(color => color.hex)`);
        assert.deepEqual(referenceQrRequest.response.palette, expectedReferencePalette, 'QR uses the cached seven-color reference fit.');
        const paletteMetricsAfterQrReference = await (await fetch(origin + '/__test__/preview-metrics')).json();
        assert.equal(paletteMetricsAfterQrReference.analysis.palette_fits - paletteMetricsBeforeQrReference.analysis.palette_fits, 0, 'QR reuses the Palette fit without reclustering.');
        const expiredQrSourceId = referenceQrRequest.form.reference_source_id;
        await evaluate(`fetch('/api/preview-sources/${expiredQrSourceId}', { method: 'DELETE' })`);
        const qrRequestsBeforeExpiryRetry = await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').length");
        await setText('[data-testid=qr-url]', 'https://example.com/reference-recovered');
        await until(() => evaluate(`toolkitRequests.filter(request => request.url === '/api/qr-code').length >= ${qrRequestsBeforeExpiryRetry + 2} && toolkitRequests.filter(request => request.url === '/api/qr-code').slice(-1)[0]?.response`), 'QR reference recovery after source expiry');
        assert.deepEqual(await evaluate("toolkitRequests.filter(request => request.url === '/api/qr-code').slice(-2).map(request => request.status)"), [404, 200], 'QR re-registers an expired reference once.');
        await evaluate("[...document.querySelectorAll('button')].find(button => button.textContent.trim() === 'Reset')?.click()");
        await until(() => evaluate("!document.querySelector('.preview-panel img')"), 'Reset clears the previous QR image');

        qrTypingMs = await evaluate(`(async () => {
            const input = document.querySelector('[data-testid=qr-url]');
            const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value').set;
            const started = performance.now();
            setter.call(input, 'https://example.com/timing-check');
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
            return await new Promise((resolve, reject) => {
                const deadline = performance.now() + 10000;
                const poll = () => {
                    const image = document.querySelector('img[alt="Live QR code preview"]');
                    if (image?.complete && image.naturalWidth > 0) requestAnimationFrame(() => resolve(performance.now() - started));
                    else if (performance.now() >= deadline) reject(Error('Timed out waiting for QR preview paint.'));
                    else requestAnimationFrame(poll);
                };
                poll();
            });
        })()`);

        if (process.env.LIVE_PREVIEW_T9_ONLY === '1') {
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log(`Passed QR T9: pending URL/color/format edits publish and scan as ${finalQrUrl}; preview/download bytes match; failed preview retry and Reset clearing pass; staged Palette references and expiry retry pass; QR cold typing-to-paint ${qrTypingMs.toFixed(1)} ms.`);
            return;
        }

        if (process.env.LIVE_PREVIEW_T8_ONLY === '1') {
            assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
            console.log(`Passed Palette T8: one final 32-color fit from the slider drag, cold selection-to-paint ${paletteCold32Ms.toFixed(1)} ms, cached seven-color revisit p95 ${paletteWarmSevenP95Ms.toFixed(1)} ms, no-fit Generate, equal tile output, and shared Palette/QR fit reuse.`);
            return;
        }

        await click('[data-testid=nav-metadata]');
        await until(() => evaluate("!!document.querySelector('button[aria-label=\"Remove palette-fixture.png\"]')"), 'return to Metadata with the Palette fixture');
        await evaluate("document.querySelector('button[aria-label=\"Remove palette-fixture.png\"]').click()");
        await until(() => evaluate("!document.querySelector('button[aria-label=\"Remove palette-fixture.png\"]')"), 'remove the temporary Palette fixture');
        await rpc('Emulation.setDeviceMetricsOverride', { width: 390, height: 1100, deviceScaleFactor: 1, mobile: true });
        await delay(250);
        assert(await evaluate('document.documentElement.scrollWidth <= 390'), 'Metadata controls fit a narrow viewport.');
        if (process.env.TOOLKIT_SCREENSHOT_PATH) {
            const screenshot = await rpc('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
            fs.writeFileSync(process.env.TOOLKIT_SCREENSHOT_PATH, Buffer.from(screenshot.data, 'base64'));
        }
        await rpc('Emulation.setDeviceMetricsOverride', { width: 1060, height: 1000, deviceScaleFactor: 1, mobile: false });
        await setText('[data-testid=metadata-title]', 'Changed title');
        await until(() => evaluate("document.querySelector('[data-testid=job-zip]').disabled && document.querySelector('[data-testid=generated-download]').disabled"), 'stale output download protection');
        await click('a[href^="/results/"]');
        await until(() => evaluate(`location.pathname === '/results/${jobId}' && !!document.querySelector('[data-testid=brand-home]') && document.body.innerText.includes('Job outputs')`), 'saved metadata job');
        assert(await evaluate("document.querySelector('.preview-panel img')?.getAttribute('src')?.includes('/static/uploads/jobs/')"));
        assert(await evaluate("document.body.innerText.includes('Card') && document.body.innerText.includes('Film')"), 'Saved outputs show persisted styles.');
        // Opening the saved-results link is a full navigation, so install this
        // compatibility fixture in the new document before its next job fetch.
        await evaluate(`{
            const previousFetch = window.fetch;
            window.fetch = async (input, init) => {
                const response = await previousFetch(input, init);
                const url = typeof input === 'string' ? input : input.url;
                if (!url.startsWith('/api/jobs/')) return response;
                const data = await response.json();
                data.outputs?.forEach(output => { delete output.metadata_options; });
                return new Response(JSON.stringify(data), { status: response.status, headers: { 'Content-Type': 'application/json' } });
            };
        }`);
        await click('[data-testid=brand-home]');
        await until(() => evaluate("location.pathname === '/' && !!document.querySelector('[data-testid=tool-card-metadata]')"), 'home from saved result');
        await evaluate('history.back()');
        await until(() => evaluate(`location.pathname === '/results/${jobId}' && document.body.innerText.includes('Job outputs') && !!document.querySelector('.preview-panel img')`), 'Back navigation to a saved result');

        assert(await evaluate("document.body.innerText.includes('Original')"), 'Historical outputs without metadata_options display Original.');

        await rpc('Emulation.setDeviceMetricsOverride', { width: 390, height: 900, deviceScaleFactor: 1, mobile: true });
        await delay(250);
        assert(await evaluate('document.documentElement.scrollWidth <= 390'), 'The saved output workspace fits a narrow viewport.');

        await rpc('Page.navigate', { url: origin + '/results/missing-browser-audit-job' });
        await until(() => evaluate("document.readyState === 'complete' && document.body.innerText.includes('Unable to load this saved job.')"), 'readable missing job result');
        await evaluate('history.back()');
        await until(() => evaluate(`location.pathname === '/results/${jobId}' && !!document.querySelector('.preview-panel img')`), 'Back navigation from a missing result');
        assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
        console.log(`Passed Metadata race/expiry checks, Border geometry matrix (20-value drag p95 ${borderDragP95Ms.toFixed(1)} ms), Metadata title typing-to-paint ${metadataTypingMs.toFixed(1)} ms, Palette drag/32-color cold ${paletteCold32Ms.toFixed(1)} ms/revisit p95 ${paletteWarmSevenP95Ms.toFixed(1)} ms, QR typing-to-paint ${qrTypingMs.toFixed(1)} ms, staged references, output reuse, saved results, and narrow-screen checks.`);
    } finally {
        if (socket && socket.readyState === WebSocket.OPEN) { rpc('Browser.close').catch(() => {}); await delay(400); socket.close(); }
        for (const child of children.reverse()) if (child.exitCode === null) child.kill();
        await delay(400);
        const resolved = path.resolve(temporaryRoot);
        assert.equal(path.dirname(resolved), path.resolve(os.tmpdir()));
        assert(path.basename(resolved).startsWith('image-toolkit-react-browser-'));
        fs.rmSync(resolved, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
    }
})().catch(error => { console.error(error); process.exitCode = 1; });

function pngFixture() {
    return rgbPngFixture(17, 13, (x, y) => [x < 17 / 2 ? 240 : 20, y < 13 / 2 ? 40 : 180, 80]);
}

function highColorPngFixture() {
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
