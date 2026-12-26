'use strict';

// Shared disposable Flask + Chrome/CDP lifecycle for named browser scenarios.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');

const projectRoot = path.resolve(__dirname, '../..');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function freePort() {
    const server = net.createServer();
    await new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(0, '127.0.0.1', resolve);
    });
    const port = server.address().port;
    await new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
    return port;
}

async function until(check, label, { timeoutMs = 30000, pollMs = 100 } = {}) {
    const deadline = performance.now() + timeoutMs;
    let lastValue = 'no response';
    while (performance.now() < deadline) {
        try {
            const value = await check();
            lastValue = String(value);
            if (value) return value;
        } catch (error) {
            if (error.failFast) throw error;
            lastValue = error.message;
        }
        await delay(pollMs);
    }
    throw new Error(`Timed out: ${label} (last check: ${lastValue})`);
}

function findChrome() {
    const candidates = [
        'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
        'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
        '/usr/bin/google-chrome',
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ];
    return process.env.CHROME_BIN || candidates.find(candidate => fs.existsSync(candidate));
}

function waitForExit(child, timeoutMs) {
    if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true);
    return new Promise(resolve => {
        const timer = setTimeout(() => resolve(false), timeoutMs);
        child.once('exit', () => {
            clearTimeout(timer);
            resolve(true);
        });
    });
}

async function stopChild(child) {
    if (!child || child.spawnError || child.exitCode !== null || child.signalCode !== null) return;
    child.kill('SIGTERM');
    if (await waitForExit(child, 5000)) return;
    child.kill('SIGKILL');
    assert(await waitForExit(child, 5000), 'A disposable browser or Flask process exits after cleanup.');
}

async function removeTemporaryRoot(root) {
    for (let attempt = 0; attempt < 4; attempt++) {
        try {
            await fs.promises.rm(root, { recursive: true, force: true, maxRetries: 2, retryDelay: 50 });
            return;
        } catch (error) {
            if (!['ENOTEMPTY', 'EBUSY', 'EPERM', 'EACCES'].includes(error.code) || attempt === 3) throw error;
            await delay(75 * (attempt + 1));
        }
    }
}

function spawnProcess(command, args, options) {
    const child = spawn(command, args, options);
    child.spawnError = null;
    child.on('error', error => { child.spawnError = error; });
    return child;
}

async function boundedFetch(url, timeoutMs = 1000) {
    return fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
}

function makeRpc(socket, { requestTimeoutMs = 30000 } = {}) {
    let nextId = 0;
    const pending = new Map();
    const browserErrors = [];
    let terminalError = null;

    function failConnection(error) {
        error.failFast = true;
        terminalError ??= error;
        for (const request of pending.values()) {
            clearTimeout(request.timer);
            request.reject(terminalError);
        }
        pending.clear();
        return terminalError;
    }

    socket.onmessage = ({ data }) => {
        let message;
        try {
            message = JSON.parse(data);
        } catch (error) {
            failConnection(Error(`Chrome CDP received an invalid message: ${error.message}`));
            return;
        }
        if (message.method === 'Runtime.exceptionThrown') browserErrors.push(message.params.exceptionDetails);
        const request = pending.get(message.id);
        if (!request) return;
        pending.delete(message.id);
        clearTimeout(request.timer);
        if (message.error) request.reject(Error(JSON.stringify(message.error)));
        else request.resolve(message.result);
    };
    socket.onclose = event => {
        failConnection(Error(`Chrome CDP connection closed (code ${event.code}).`));
    };
    socket.onerror = () => {
        failConnection(Error(`Chrome CDP WebSocket error (ready state ${socket.readyState}).`));
    };

    const rpc = (method, params = {}) => new Promise((resolve, reject) => {
        if (terminalError) return reject(terminalError);
        if (socket.readyState !== WebSocket.OPEN) {
            return reject(failConnection(Error(`Chrome CDP is not open for ${method} (ready state ${socket.readyState}).`)));
        }

        const id = ++nextId;
        const timer = setTimeout(() => {
            failConnection(Error(`Chrome CDP command ${method} (request ${id}) timed out after ${requestTimeoutMs} ms.`));
        }, requestTimeoutMs);
        pending.set(id, { resolve, reject, timer });
        try {
            socket.send(JSON.stringify({ id, method, params }));
        } catch (cause) {
            failConnection(Error(`Chrome CDP send failed for ${method} (request ${id}): ${cause.message}`));
        }
    });
    return { rpc, browserErrors };
}

function makePage({ rpc, origin }) {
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

    async function setInput(selector, value) {
        return evaluate(`(() => {
            const element = document.querySelector(${JSON.stringify(selector)});
            if (!element) throw Error('Cannot set missing input ${selector}');
            const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value').set;
            setter.call(element, ${JSON.stringify(value)});
            element.dispatchEvent(new Event('input', { bubbles: true }));
            element.dispatchEvent(new Event('change', { bubbles: true }));
            return element.value;
        })()`);
    }

    async function setFiles(files) {
        await rpc('DOM.enable');
        const { root } = await rpc('DOM.getDocument', { depth: -1 });
        const { nodeId } = await rpc('DOM.querySelector', {
            nodeId: root.nodeId,
            selector: '[data-testid=dock-file-input]',
        });
        assert(nodeId, 'The workspace upload input is available.');
        await rpc('DOM.setFileInputFiles', { files, nodeId });
        await evaluate("document.querySelector('[data-testid=dock-file-input]').dispatchEvent(new Event('change', { bubbles: true }))");
    }

    return {
        origin,
        rpc,
        evaluate,
        click,
        setInput,
        setText: setInput,
        setFiles,
        navigate: route => rpc('Page.navigate', { url: new URL(route, origin).href }),
        until,
        delay,
    };
}

async function restorePageInterceptors(page) {
    await page.evaluate(`(() => {
        if (window.__harnessNativeFetch) window.fetch = window.__harnessNativeFetch;
        if (window.__harnessNativeTimers) Object.assign(window, window.__harnessNativeTimers);
    })()`);
}

async function installRequestLog(page) {
    await page.evaluate(`(() => {
        if (window.__harnessRequestLoggerFetch) return;
        window.toolkitRequests = [];
        window.__harnessNativeFetch = window.fetch;
        window.__harnessNativeTimers = {
            setTimeout: window.setTimeout,
            clearTimeout: window.clearTimeout,
            setInterval: window.setInterval,
            clearInterval: window.clearInterval,
            requestAnimationFrame: window.requestAnimationFrame,
            cancelAnimationFrame: window.cancelAnimationFrame,
        };
        const nativeFetch = window.fetch;
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            let entry;
            if (url.startsWith('/api/') || url.startsWith('/process-') || url.startsWith('/white-border')) {
                const body = init.body;
                const form = body instanceof FormData
                    ? Object.fromEntries([...body.entries()].map(([key, value]) => [key, value instanceof File ? { name: value.name, type: value.type, size: value.size } : value]))
                    : null;
                let payload = null;
                if (typeof body === 'string') { try { payload = JSON.parse(body); } catch {} }
                entry = { url, form, payload, done: false };
                window.toolkitRequests.push(entry);
            }
            const response = await nativeFetch(input, init);
            if (entry && response.headers.get('content-type')?.includes('application/json')) {
                entry.response = await response.clone().json();
            }
            if (entry) { entry.status = response.status; entry.done = true; }
            return response;
        };
        window.__harnessRequestLoggerFetch = window.fetch;
    })()`);
}

async function openHome(page) {
    await page.rpc('Runtime.enable');
    await page.rpc('Page.enable');
    await page.rpc('Emulation.setDeviceMetricsOverride', { width: 1060, height: 1000, deviceScaleFactor: 1, mobile: false });
    await page.navigate('/');
    await page.until(
        () => page.evaluate("document.readyState === 'complete' && !!document.querySelector('[data-testid=tool-card-qrcode]')"),
        'redesigned home',
    );
    await installRequestLog(page);
    await delay(400);
}

async function runBrowserScenario(name, scenario) {
    assert.equal(typeof WebSocket, 'function', 'This check requires Node 22 or newer.');
    const browserPath = findChrome();
    assert(browserPath, 'Set CHROME_BIN to your Chrome executable.');
    const temporaryRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'image-toolkit-react-browser-'));
    const profileRoot = path.join(temporaryRoot, 'profile');
    const children = [];
    let server = null;
    let socket = null;
    let page = null;
    let primaryError = null;
    let serverLog = '';

    try {
        const port = await freePort();
        const debugPort = await freePort();
        const origin = process.env.TOOLKIT_BASE_URL || `http://127.0.0.1:${port}`;
        if (!process.env.TOOLKIT_BASE_URL) {
            server = spawnProcess(process.env.PYTHON || 'python3', ['-c',
                "import socket; socket.getfqdn = lambda host=None: host or 'localhost'; from unittest.mock import patch; from services.job_store import JobStore; patch.object(JobStore, 'mark_incomplete_jobs_failed').start(); import runpy; runpy.run_path('app.py', run_name='__main__')",
            ], {
                cwd: projectRoot,
                windowsHide: true,
                stdio: ['ignore', 'pipe', 'pipe'],
                env: {
                    ...process.env,
                    DEV: '0',
                    TOOLKIT_RELOAD: '0',
                    HOST: '127.0.0.1',
                    PORT: String(port),
                    PYTHONDONTWRITEBYTECODE: '1',
                    SECRET_KEY: crypto.randomBytes(32).toString('hex'),
                    TOOLKIT_TEST_METRICS: '1',
                    TOOLKIT_JOB_STORE: path.join(temporaryRoot, 'jobs'),
                    TOOLKIT_UPLOAD_ROOT: path.join(temporaryRoot, 'uploads', 'jobs'),
                    TOOLKIT_PREVIEW_ROOT: path.join(temporaryRoot, 'preview-sources'),
                },
            });
            server.stdout.on('data', data => { serverLog = (serverLog + data).slice(-6000); });
            server.stderr.on('data', data => { serverLog = (serverLog + data).slice(-6000); });
            children.push(server);
        }
        try {
            await until(async () => {
                if (server?.spawnError) {
                    server.spawnError.failFast = true;
                    throw server.spawnError;
                }
                return (await boundedFetch(origin + '/healthz')).ok;
            }, `${name} Flask readiness`);
        } catch (error) {
            const output = server ? `\nFlask startup output:\n${serverLog}` : '';
            throw new Error(`${error.message}${output}`);
        }

        const browser = spawnProcess(browserPath, [
            '--headless=new', '--enable-webgl', '--enable-unsafe-swiftshader', '--use-gl=angle', '--use-angle=swiftshader',
            '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
            '--user-data-dir=' + profileRoot, '--remote-debugging-port=' + debugPort, 'about:blank',
        ], { windowsHide: true, stdio: 'ignore' });
        browser.processRole = 'chrome';
        children.push(browser);
        let target;
        await until(async () => {
            if (browser.spawnError) {
                browser.spawnError.failFast = true;
                throw browser.spawnError;
            }
            target = (await (await boundedFetch(`http://127.0.0.1:${debugPort}/json/list`)).json()).find(item => item.type === 'page');
            return !!target;
        }, `${name} Chrome startup`);
        assert(fs.existsSync(profileRoot), 'Chrome creates its profile beneath the disposable scenario root.');

        socket = new WebSocket(target.webSocketDebuggerUrl);
        let socketTimer;
        try {
            await Promise.race([
                new Promise((resolve, reject) => {
                    socket.onopen = resolve;
                    socket.onerror = reject;
                }),
                new Promise((_, reject) => {
                    socketTimer = setTimeout(() => reject(Error(`${name} Chrome CDP connection timed out.`)), 10000);
                }),
            ]);
        } finally {
            clearTimeout(socketTimer);
        }
        const { rpc, browserErrors } = makeRpc(socket);
        page = makePage({ rpc, origin });
        return await scenario({
            ...page,
            name,
            temporaryRoot,
            profileRoot,
            serverOwned: !process.env.TOOLKIT_BASE_URL,
            browserErrors,
        });
    } catch (error) {
        primaryError = error;
        throw error;
    } finally {
        const cleanupErrors = [];
        if (socket && socket.readyState === WebSocket.OPEN) {
            if (page) {
                try { await restorePageInterceptors(page); } catch {}
                try { await page.rpc('Browser.close'); } catch {}
            }
            socket.close();
        }
        const browser = children.find(child => child.processRole === 'chrome');
        if (browser && !browser.spawnError) await waitForExit(browser, 2000);
        for (const child of children.reverse()) {
            try { await stopChild(child); } catch (error) { cleanupErrors.push(error); }
        }
        if (server && !server.spawnError && server.exitCode === null && server.signalCode === null) {
            cleanupErrors.push(Error('Disposable Flask process did not report an exit.'));
        }

        const resolvedRoot = path.resolve(temporaryRoot);
        try {
            assert.equal(path.dirname(resolvedRoot), path.resolve(os.tmpdir()));
            assert(path.basename(resolvedRoot).startsWith('image-toolkit-react-browser-'));
            await removeTemporaryRoot(resolvedRoot);
            assert.equal(fs.existsSync(profileRoot), false, 'Chrome profile is removed after the scenario.');
            assert.equal(fs.existsSync(resolvedRoot), false, 'Scenario storage is removed after the scenario.');
        } catch (error) {
            cleanupErrors.push(error);
        }
        if (cleanupErrors.length) {
            if (primaryError) throw new AggregateError([primaryError, ...cleanupErrors], `${name} failed and cleanup reported an error.`);
            throw new AggregateError(cleanupErrors, `${name} cleanup failed.`);
        }
    }
}

module.exports = {
    delay,
    installRequestLog,
    openHome,
    runBrowserScenario,
    restorePageInterceptors,
    until,
};
