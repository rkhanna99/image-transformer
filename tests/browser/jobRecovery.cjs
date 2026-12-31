'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { openHome } = require('./harness.cjs');
const { makeTinyPngFixture } = require('./workspace.cjs');

const names = ['recovery-a.png', 'recovery-b.png', 'recovery-c.png'];

async function openRecoveryWorkspace(page, tool) {
    await openHome(page);
    await page.click(`[data-testid=tool-card-${tool}]`);
    await page.until(
        () => page.evaluate(`location.pathname === '/${tool}' && !!document.querySelector('[data-testid=dock-file-input]')`),
        `${tool} recovery workspace`,
    );

    const fixtureRoot = path.join(page.temporaryRoot, 'fixtures', tool);
    fs.mkdirSync(fixtureRoot, { recursive: true });
    const files = names.map((name, index) => {
        const sourceRoot = path.join(fixtureRoot, String(index));
        fs.mkdirSync(sourceRoot, { recursive: true });
        const filePath = path.join(sourceRoot, name);
        fs.writeFileSync(filePath, makeTinyPngFixture());
        return filePath;
    });
    await page.setFiles(files);
    await page.until(
        () => page.evaluate(`document.querySelectorAll('button[aria-label^="Select recovery-"]').length === ${names.length}`),
        'three distinct recovery sources',
    );
    await page.evaluate(`(() => {
        window.__jobDownloadCaptures = [];
        window.__jobNativeAnchorClick = HTMLAnchorElement.prototype.click;
        HTMLAnchorElement.prototype.click = function() {
            window.__jobDownloadCaptures.push(this.href);
        };
    })()`);

    if (tool === 'metadata') {
        for (const name of names) {
            await selectSource(page, name);
            await page.setInput('[data-testid=latitude]', '0');
            await page.setInput('[data-testid=longitude]', '0');
        }
    }
    await selectSource(page, names[0]);
}

async function selectSource(page, name) {
    const selected = await page.evaluate(`(() => {
        const button = document.querySelector(${JSON.stringify(`button[aria-label="Select ${name}"]`)});
        if (!button) return false;
        button.click();
        return true;
    })()`);
    assert.equal(selected, true, 'The requested source is still in the workspace.');
    await page.until(
        () => page.evaluate(`document.querySelector(${JSON.stringify(`button[aria-label="Select ${name}"]`)})?.parentElement?.className.includes('scale-105') || false`),
        'selected recovery source',
    );
}

async function installStatusInterruption(page, { mode, oldSubmitRoute, newerSubmitRoute }) {
    await page.evaluate(`(() => {
        const state = {
            mode: ${JSON.stringify(mode)},
            oldSubmitRoute: ${JSON.stringify(oldSubmitRoute)},
            newerSubmitRoute: ${JSON.stringify(newerSubmitRoute)},
            oldJobId: null,
            newerJobId: null,
            firstPollFailed: false,
            statusCalls: 0,
            newerStatusCalls: 0,
            retryJob: null,
            newerRetryJob: null,
            newerFailedJobId: null,
            mismatchedResponseReturned: false,
        };
        const previousFetch = window.fetch;
        state.previousFetch = previousFetch;
        window.__jobRecovery = state;
        const jsonResponse = (response, job) => new Response(JSON.stringify(job), {
            status: response.status,
            headers: { 'Content-Type': 'application/json' },
        });
        const reverseParallelOutputs = job => {
            for (const key of ['outputs', 'preview_urls', 'image_urls', 'download_filenames']) {
                if (Array.isArray(job[key])) job[key].reverse();
            }
        };
        window.fetch = async (input, init = {}) => {
            const url = typeof input === 'string' ? input : input.url;
            const route = new URL(url, location.origin).pathname;
            if (route === state.oldSubmitRoute && !state.oldJobId) {
                const response = await previousFetch(input, init);
                const job = await response.clone().json();
                state.oldJobId = job.id;
                state.oldSubmission = job;
                job.status = 'running';
                return jsonResponse(response, job);
            }
            if (state.mode === 'identity-mismatch' && state.oldJobId && route === state.newerSubmitRoute && !state.newerJobId) {
                const response = await previousFetch(input, init);
                const job = await response.clone().json();
                state.newerJobId = job.id;
                job.status = 'running';
                return jsonResponse(response, job);
            }
            if (state.newerJobId && route === '/api/jobs/' + state.newerJobId) {
                state.newerStatusCalls += 1;
                if (state.newerStatusCalls === 1) throw new Error('Synthetic second status interruption');
                const response = await previousFetch(input, init);
                state.newerRetryJob = await response.clone().json();
                return response;
            }
            if (state.mode === 'newer-fails' && route === state.newerSubmitRoute && !state.newerFailedJobId) {
                const response = await previousFetch(input, init);
                const job = await response.clone().json();
                state.newerFailedJobId = job.id;
                job.status = 'failed';
                job.error = 'Synthetic terminal failure';
                return jsonResponse(response, job);
            }
            if (state.oldJobId && route === '/api/jobs/' + state.oldJobId) {
                state.statusCalls += 1;
                if (state.statusCalls === 1) {
                    state.firstPollFailed = true;
                    throw new Error('Synthetic transient status interruption');
                }
                const response = await previousFetch(input, init);
                const job = await response.json();
                if (state.mode === 'terminal-failure') {
                    job.status = 'failed';
                    job.error = 'Synthetic recovery failure';
                } else if (state.mode === 'identity-mismatch' && state.statusCalls === 2) {
                    job.id = state.newerJobId;
                    state.mismatchedResponseReturned = true;
                } else if (state.mode === 'ordering') {
                    reverseParallelOutputs(job);
                }
                state.retryJob = job;
                return jsonResponse(response, job);
            }
            return previousFetch(input, init);
        };
    })()`);
}

async function getSubmittedJobId(page, route, previousCount = 0) {
    return page.until(
        () => page.evaluate(`(() => {
            const requests = window.toolkitRequests.filter(request => request.url === ${JSON.stringify(route)});
            return requests.length > ${previousCount} ? requests.at(-1).response?.id || '' : '';
        })()`),
        `accepted ${route} job`,
    );
}

async function waitForOldJobId(page, route) {
    const result = await page.until(
        () => page.evaluate(`(() => {
            const request = window.toolkitRequests.filter(item => item.url === ${JSON.stringify(route)}).at(-1);
            if (window.__jobRecovery.oldJobId) return { accepted: true, id: window.__jobRecovery.oldJobId };
            if (request?.done && request.status >= 400)
                return { accepted: false, status: request.status, error: request.response?.error || '' };
            return null;
        })()`),
        'older job submission',
    );
    assert.equal(result.accepted, true, `The older job submission was rejected (${result.status || 'no status'}: ${result.error || 'no safe error'}).`);
    return result.id;
}

async function waitForRecovery(page) {
    await page.until(
        () => page.evaluate("Array.from(document.querySelectorAll('button')).some(button => button.textContent.trim() === 'Retry status')"),
        'recovery action after the transient polling error',
    );
}

async function readSubmittedIds(page, route, requestIndex = 0) {
    return page.evaluate(`(() => {
        const request = window.toolkitRequests.filter(item => item.url === ${JSON.stringify(route)})[${requestIndex}];
        const payload = JSON.parse(request.form.payload);
        return payload.images
            ? payload.images.map(image => image.clientImageId)
            : payload.clientImageIds;
    })()`);
}

async function waitForSavedLink(page, jobId) {
    await page.until(
        () => page.evaluate(`!!document.querySelector('a[href="/results/${jobId}"]')`),
        'saved results link',
    );
}

async function clickRetryTwice(page) {
    await page.evaluate(`(() => {
        const retry = Array.from(document.querySelectorAll('button')).find(button => button.textContent.trim() === 'Retry status');
        retry?.click();
        retry?.click();
    })()`);
}

async function clickRetryAt(page, index) {
    await page.evaluate(`(() => {
        const buttons = Array.from(document.querySelectorAll('button')).filter(button => button.textContent.trim() === 'Retry status');
        buttons[${index}]?.click();
        buttons[${index}]?.click();
    })()`);
}

async function runOrderingRecovery(page, tool) {
    const oldSubmitRoute = tool === 'metadata' ? '/process-images' : '/white-border';
    const newerSubmitRoute = tool === 'metadata' ? '/process-image' : '/white-border';
    await openRecoveryWorkspace(page, tool);
    await installStatusInterruption(page, { mode: 'ordering', oldSubmitRoute, newerSubmitRoute });

    await page.click('[data-testid=generate-all]');
    const oldJobId = await waitForOldJobId(page, oldSubmitRoute);
    const submittedIds = await readSubmittedIds(page, oldSubmitRoute);
    assert.equal(submittedIds.length, 3, 'The first job snapshots all three sources in client order.');
    await waitForRecovery(page);
    assert.equal(await page.evaluate('window.__jobRecovery.statusCalls'), 1, 'Only one status request stream was attempted before recovery.');

    await selectSource(page, names[1]);
    if (tool === 'metadata') await page.setInput('[data-testid=metadata-title]', 'Newer B title');
    const priorNewerCount = await page.evaluate(`window.toolkitRequests.filter(request => request.url === ${JSON.stringify(newerSubmitRoute)}).length`);
    await page.click('[data-testid=generate-selected]');
    const newerJobId = await getSubmittedJobId(page, newerSubmitRoute, priorNewerCount);
    await waitForSavedLink(page, newerJobId);
    const newerLink = await page.evaluate("document.querySelector('a[href^=\"/results/\"]')?.getAttribute('href')");
    assert.equal(newerLink, `/results/${newerJobId}`, 'The newer successful job exposes its saved link.');

    await selectSource(page, names[2]);
    await page.evaluate(`document.querySelector(${JSON.stringify(`button[aria-label="Remove ${names[2]}"]`)})?.click()`);
    await page.until(
        () => page.evaluate(`!document.querySelector('button[aria-label="Select ${names[2]}"]')`),
        'remove C before A recovers',
    );

    await clickRetryTwice(page);
    await page.until(
        () => page.evaluate(`document.querySelector('[data-testid=recovered-saved-link][href="/results/${oldJobId}"]') !== null`),
        'separate saved-results link for superseded recovery',
    );
    await page.until(
        () => page.evaluate("!Array.from(document.querySelectorAll('button')).some(button => button.textContent.trim() === 'Retry status')"),
        'terminal recovery clears its retry action',
    );
    assert.equal(await page.evaluate('window.__jobRecovery.statusCalls'), 2, 'Retry uses one status request and does not resubmit the export.');

    const clientA = submittedIds[0];
    const expectedA = await page.evaluate(`(() => {
        const job = window.__jobRecovery.retryJob;
        const index = job.outputs.findIndex(output => output.client_image_id === ${JSON.stringify(clientA)});
        return { index, url: job.preview_urls[index] };
    })()`);
    assert(expectedA.index >= 0, 'The reverse completion still correlates A by its client ID.');

    await selectSource(page, names[0]);
    const aResult = await page.evaluate(`(() => ({
        image: document.querySelector('.preview-panel img')?.getAttribute('src') || '',
        zipDisabled: document.querySelector('[data-testid=job-zip]')?.disabled,
        savedLink: document.querySelector('a[href^="/results/"]')?.getAttribute('href') || '',
    }))()`);
    assert(aResult.image.includes(expectedA.url), 'A publishes its matching member despite the response returning outputs in reverse order.');
    assert.equal(aResult.savedLink, `/results/${oldJobId}`, 'The recovered job keeps an accessible saved-results link.');
    assert.equal(aResult.zipDisabled, true, 'A retains its original A+B+C snapshot after B changes and C is removed.');

    await selectSource(page, names[1]);
    const bResult = await page.evaluate(`(() => ({
        image: document.querySelector('.preview-panel img')?.getAttribute('src') || '',
        downloadDisabled: document.querySelector('[data-testid=generated-download]')?.disabled,
        savedLink: document.querySelector('a[href^="/results/"]')?.getAttribute('href') || '',
        recoveredLink: document.querySelector('[data-testid=recovered-saved-link]')?.getAttribute('href') || '',
    }))()`);
    assert(bResult.image.includes(`/static/uploads/jobs/${newerJobId}/`), 'Late A recovery never replaces B’s newer artifact.');
    assert.equal(bResult.downloadDisabled, false, 'B’s current standalone download remains available.');
    assert.equal(bResult.savedLink, `/results/${newerJobId}`, 'B remains the current job after A recovers.');
    assert.equal(bResult.recoveredLink, `/results/${oldJobId}`, 'The superseded recovery keeps a separate saved-results link.');
    await page.click('[data-testid=job-zip]');
    const zipHref = await page.evaluate('window.__jobDownloadCaptures.at(-1) || ""');
    assert(zipHref.endsWith(`/download-all/${newerJobId}`), 'The current batch ZIP still targets B after A recovers.');
    await page.evaluate(`Array.from(document.querySelectorAll('button')).find(button => button.textContent.trim() === 'Dismiss')?.click()`);
    await page.until(
        () => page.evaluate("!document.querySelector('[data-testid=recovered-saved-link]')"),
        'dismissed superseded-result link',
    );
    assert(
        await page.evaluate("document.querySelector('[role=status]')?.textContent.includes('Newer results were kept')"),
        'Dismissing the saved link preserves the completion notice.',
    );
}

async function scenarioRecoveryOrdering(page) {
    await runOrderingRecovery(page, 'metadata');
    await runOrderingRecovery(page, 'border');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed Metadata and Border recovery ordering, immutable snapshots, reverse output correlation, removed sources, saved links, and retry without resubmission.');
}

async function scenarioRecoveryAfterNewerFailure(page) {
    await openRecoveryWorkspace(page, 'metadata');
    await installStatusInterruption(page, {
        mode: 'newer-fails',
        oldSubmitRoute: '/process-images',
        newerSubmitRoute: '/process-image',
    });
    await page.click('[data-testid=generate-all]');
    const oldJobId = await waitForOldJobId(page, '/process-images');
    await waitForRecovery(page);

    await selectSource(page, names[1]);
    const priorCount = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/process-image').length");
    await page.click('[data-testid=generate-selected]');
    const failedNewerId = await getSubmittedJobId(page, '/process-image', priorCount);
    assert.equal(await page.evaluate('window.__jobRecovery.newerFailedJobId'), failedNewerId);

    await clickRetryTwice(page);
    await waitForSavedLink(page, oldJobId);
    await selectSource(page, names[1]);
    const recoveredPreview = await page.evaluate("document.querySelector('.preview-panel img')?.getAttribute('src') || ''");
    assert(recoveredPreview.includes(`/static/uploads/jobs/${oldJobId}/`), 'A successful older recovery publishes when the newer submission failed terminally.');
    await page.click('[data-testid=job-zip]');
    const zipHref = await page.evaluate('window.__jobDownloadCaptures.at(-1) || ""');
    assert(zipHref.endsWith(`/download-all/${oldJobId}`), 'A successful recovery becomes the current ZIP when the newer submission failed.');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed failed-newer-submission recovery: only accepted successes advance publication order.');
}

async function scenarioRecoveryTerminalFailure(page) {
    await openRecoveryWorkspace(page, 'metadata');
    await installStatusInterruption(page, {
        mode: 'terminal-failure',
        oldSubmitRoute: '/process-images',
        newerSubmitRoute: '/process-image',
    });
    await page.click('[data-testid=generate-all]');
    await waitForOldJobId(page, '/process-images');
    await waitForRecovery(page);
    await clickRetryTwice(page);
    await page.until(
        () => page.evaluate("!Array.from(document.querySelectorAll('button')).some(button => button.textContent.trim() === 'Retry status')"),
        'terminally failed recovery clears once',
    );
    assert.equal(await page.evaluate('window.__jobRecovery.statusCalls'), 2);
    assert.equal(await page.evaluate("document.querySelector('[data-testid=generated-download]')"), null, 'A terminally failed job publishes no artifact.');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed terminal recovery failure cleanup without resubmission.');
}

async function scenarioRecoveryIdentityMismatch(page) {
    await openRecoveryWorkspace(page, 'metadata');
    await installStatusInterruption(page, {
        mode: 'identity-mismatch',
        oldSubmitRoute: '/process-images',
        newerSubmitRoute: '/process-image',
    });
    await page.click('[data-testid=generate-all]');
    const oldJobId = await waitForOldJobId(page, '/process-images');
    await waitForRecovery(page);

    await selectSource(page, names[1]);
    const priorCount = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/process-image').length");
    await page.click('[data-testid=generate-selected]');
    const newerJobId = await getSubmittedJobId(page, '/process-image', priorCount);
    await page.until(
        () => page.evaluate("Array.from(document.querySelectorAll('button')).filter(button => button.textContent.trim() === 'Retry status').length === 2"),
        'both jobs retain independent recovery entries',
    );

    await clickRetryAt(page, 0);
    await page.until(
        () => page.evaluate(`window.__jobRecovery.mismatchedResponseReturned && (() => {
            const retries = Array.from(document.querySelectorAll('button')).filter(button => button.textContent.trim() === 'Retry status');
            return retries.length === 2 && retries.every(button => !button.disabled);
        })()`),
        'a mismatched status identity leaves both recovery entries intact',
    );
    assert.equal(await page.evaluate('window.__jobRecovery.statusCalls'), 2);
    assert.equal(await page.evaluate('window.__jobRecovery.newerStatusCalls'), 1);

    await page.evaluate("window.__jobRecovery.mode = 'ordering'");
    await clickRetryAt(page, 0);
    await page.until(
        () => page.evaluate("Array.from(document.querySelectorAll('button')).filter(button => button.textContent.trim() === 'Retry status').length === 1"),
        'A recovers without consuming B pending state',
    );
    await clickRetryAt(page, 0);
    await waitForSavedLink(page, newerJobId);
    assert.equal(await page.evaluate('window.__jobRecovery.newerStatusCalls'), 2);

    await selectSource(page, names[1]);
    const bPreview = await page.evaluate("document.querySelector('.preview-panel img')?.getAttribute('src') || ''");
    assert(bPreview.includes(`/static/uploads/jobs/${newerJobId}/`), 'B remains publishable after A received a mismatched status identity.');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed recovery identity guard: A cannot consume B pending data.');
}

module.exports = {
    scenarioRecoveryOrdering,
    scenarioRecoveryAfterNewerFailure,
    scenarioRecoveryTerminalFailure,
    scenarioRecoveryIdentityMismatch,
};
