'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { openHome } = require('./harness.cjs');
const { makeTinyPngFixture } = require('./workspace.cjs');

const duplicateName = 'shared.png';

async function openWorkspaceWithDuplicateNames(page, tool) {
    await openHome(page);
    await page.click(`[data-testid=tool-card-${tool}]`);
    await page.until(
        () => page.evaluate(`location.pathname === '/${tool}' && !!document.querySelector('[data-testid=dock-file-input]')`),
        `${tool} workspace`,
    );

    const fixtureRoot = path.join(page.temporaryRoot, 'fixtures', tool);
    const firstDirectory = path.join(fixtureRoot, 'first');
    const secondDirectory = path.join(fixtureRoot, 'second');
    fs.mkdirSync(firstDirectory, { recursive: true });
    fs.mkdirSync(secondDirectory, { recursive: true });
    const firstPath = path.join(firstDirectory, duplicateName);
    const secondPath = path.join(secondDirectory, duplicateName);
    fs.writeFileSync(firstPath, makeTinyPngFixture());
    fs.writeFileSync(secondPath, makeTinyPngFixture());
    await page.setFiles([firstPath, secondPath]);
    await page.until(
        () => page.evaluate(`document.querySelectorAll('button[aria-label="Select ${duplicateName}"]').length === 2`),
        'two separate sources with the same display name',
    );
    if (tool === 'metadata') {
        for (const index of [0, 1]) {
            await selectSource(page, index);
            await page.setInput('[data-testid=latitude]', '0');
            await page.setInput('[data-testid=longitude]', '0');
        }
        await selectSource(page, 0);
    }
}

async function selectSource(page, index) {
    const selected = await page.evaluate(`(() => {
        const buttons = document.querySelectorAll('button[aria-label="Select ${duplicateName}"]');
        if (!buttons[${index}]) return false;
        buttons[${index}].click();
        return true;
    })()`);
    assert.equal(selected, true, `Source ${index + 1} remains in the workspace.`);
}

async function submitJobId(page, requestUrl, previousCount = 0) {
    return page.until(
        () => page.evaluate(`(() => {
            const requests = window.toolkitRequests.filter(request => request.url === ${JSON.stringify(requestUrl)});
            return requests.length > ${previousCount} ? requests.at(-1).response?.id || '' : '';
        })()`),
        `accepted ${requestUrl} job`,
    );
}

async function waitForZip(page, enabled, label) {
    await page.until(
        () => page.evaluate(`(() => {
            const button = document.querySelector('[data-testid=job-zip]');
            return !!button && button.disabled === ${enabled ? 'false' : 'true'};
        })()`),
        label,
    );
}

async function installAnchorCapture(page) {
    await page.evaluate(`(() => {
        window.__batchDownloadCaptures = [];
        window.__batchNativeAnchorClick = HTMLAnchorElement.prototype.click;
        HTMLAnchorElement.prototype.click = function() {
            window.__batchDownloadCaptures.push({ href: this.href, filename: this.download });
        };
    })()`);
}

async function clickWorkspaceDownload(page) {
    await page.click('[data-testid=generated-download]');
    return page.evaluate('window.__batchDownloadCaptures.at(-1)');
}

async function assertDownload(page, link, jobId) {
    assert(link, 'The browser requested a standalone artifact download.');
    assert(link.href.includes(`/download/${jobId}/`), 'The standalone link belongs to its own job.');
    const response = await fetch(link.href);
    assert.equal(response.status, 200, 'A standalone artifact remains independently downloadable.');
    assert(response.headers.get('content-type')?.startsWith('image/'));
    assert((await response.arrayBuffer()).byteLength > 0);
}

async function waitForJobCompletion(page, jobId) {
    await page.until(
        () => page.evaluate(`window.toolkitRequests.some(request => request.response?.id === ${JSON.stringify(jobId)} && request.response?.status === 'succeeded') || window.toolkitRequests.some(request => request.url === ${JSON.stringify(`/api/jobs/${jobId}`)} && request.response?.status === 'succeeded')`),
        'terminal job status',
    );
}

function metadataRequestSourceIds(page) {
    return page.evaluate(`(() => {
        const request = window.toolkitRequests.filter(item => item.url === '/process-images').at(-1);
        return request ? JSON.parse(request.form.payload).images.map(image => image.clientImageId) : [];
    })()`);
}

async function scenarioMetadataBatchFreshness(page) {
    await openWorkspaceWithDuplicateNames(page, 'metadata');
    await installAnchorCapture(page);

    await page.evaluate(`(() => {
        window.__batchRetry = { calls: 0 };
        const previousFetch = window.fetch;
        window.__batchRetry.previousFetch = previousFetch;
        window.fetch = async (input, init) => {
            const url = typeof input === 'string' ? input : input.url;
            if (url.startsWith('/api/jobs/') && window.__batchRetry.calls++ === 0) {
                throw Error('synthetic one-time status interruption');
            }
            const response = await previousFetch(input, init);
            if (url !== '/process-images') return response;
            const job = await response.json();
            if (job.status === 'succeeded') job.status = 'running';
            return new Response(JSON.stringify(job), {
                status: response.status,
                headers: { 'Content-Type': 'application/json' },
            });
        };
    })()`);
    await page.click('[data-testid=generate-all]');
    const firstJobId = await submitJobId(page, '/process-images');
    const submittedIds = await metadataRequestSourceIds(page);
    assert.equal(submittedIds.length, 2);
    assert.notEqual(submittedIds[0], submittedIds[1], 'Same-named uploads keep distinct client identities.');
    await page.until(
        () => page.evaluate("Array.from(document.querySelectorAll('button')).some(button => button.textContent.trim() === 'Retry status')"),
        'retry after an interrupted status poll',
    );
    assert.equal(await page.evaluate('window.__batchRetry.calls'), 1);
    await page.evaluate(`window.fetch = window.__batchRetry.previousFetch`);
    await page.evaluate(`(() => {
        const button = Array.from(document.querySelectorAll('button')).find(item => item.textContent.trim() === 'Retry status');
        button?.click();
    })()`);
    await waitForJobCompletion(page, firstJobId);
    await waitForZip(page, true, 'retried batch becomes downloadable');

    const firstArtifact = await clickWorkspaceDownload(page);
    await assertDownload(page, firstArtifact, firstJobId);

    await selectSource(page, 1);
    const originalTitle = await page.evaluate("document.querySelector('[data-testid=metadata-title]').value");
    await page.setInput('[data-testid=metadata-title]', 'Changed second source');
    const previousMetadataJobs = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/process-image').length");
    await page.click('[data-testid=generate-selected]');
    const secondJobId = await submitJobId(page, '/process-image', previousMetadataJobs);
    await waitForJobCompletion(page, secondJobId);
    await waitForZip(page, true, 'the regenerated single-source batch is current');

    await selectSource(page, 0);
    await waitForZip(page, false, 'the old A+B ZIP is disabled after only B is regenerated');
    assert.equal(await page.evaluate("document.querySelector('[data-testid=generated-download]').disabled"), false,
        'A still-current standalone output stays enabled while its old batch ZIP is blocked.');
    const firstAfterRegeneration = await clickWorkspaceDownload(page);
    await assertDownload(page, firstAfterRegeneration, firstJobId);

    await selectSource(page, 1);
    assert.equal(await page.evaluate("document.querySelector('[data-testid=generated-download]').disabled"), false);
    const secondArtifact = await clickWorkspaceDownload(page);
    await assertDownload(page, secondArtifact, secondJobId);

    await page.setInput('[data-testid=metadata-title]', originalTitle);
    await selectSource(page, 0);
    await waitForZip(page, true, 'reverting B restores the original batch ZIP');

    await page.evaluate(`(() => {
        const previousFetch = window.fetch;
        window.__batchSavedFetch = previousFetch;
        window.__batchSavedResponse = false;
        window.fetch = async (input, init) => {
            const url = typeof input === 'string' ? input : input.url;
            const response = await previousFetch(input, init);
            if (url !== ${JSON.stringify(`/api/jobs/${firstJobId}`)}) return response;
            const job = await response.json();
            for (const output of job.outputs || []) delete output.client_image_id;
            window.__batchSavedResponse = true;
            return new Response(JSON.stringify(job), {
                status: response.status,
                headers: { 'Content-Type': 'application/json' },
            });
        };
        history.pushState({}, '', ${JSON.stringify(`/results/${firstJobId}`)});
        window.dispatchEvent(new PopStateEvent('popstate'));
    })()`);
    await page.until(
        () => page.evaluate("window.__batchSavedResponse && location.pathname.startsWith('/results/') && document.body.innerText.includes('Job outputs')"),
        'deep-linked historical job without client IDs',
    );
    await waitForZip(page, true, 'saved history ignores workspace-only identity and freshness');
    await page.evaluate(`window.fetch = window.__batchSavedFetch`);

    await page.evaluate(`(() => {
        const button = Array.from(document.querySelectorAll('button')).find(item => item.textContent.includes('Download image'));
        button?.click();
    })()`);
    const savedDownload = await page.evaluate('window.__batchDownloadCaptures.at(-1)');
    await assertDownload(page, savedDownload, firstJobId);

    await page.evaluate("history.back()");
    await page.until(() => page.evaluate("location.pathname === '/metadata' && !!document.querySelector('[data-testid=metadata-title]')"), 'return to Metadata workspace');
    await page.evaluate(`(() => {
        const buttons = document.querySelectorAll('button[aria-label="Remove ${duplicateName}"]');
        buttons[1]?.click();
    })()`);
    await page.until(() => page.evaluate(`document.querySelectorAll('button[aria-label="Select ${duplicateName}"]').length === 1`), 'second source removed after completion');
    await waitForZip(page, false, 'removing a completed batch member disables its ZIP');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed Metadata batch freshness, same-name identity, retry, historical no-ID ZIP, standalone downloads, restoration, and post-completion removal.');
}

async function scenarioBorderBatchFreshness(page) {
    await openWorkspaceWithDuplicateNames(page, 'border');
    await page.click('[data-testid=generate-all]');
    const firstJobId = await submitJobId(page, '/white-border');
    await waitForJobCompletion(page, firstJobId);
    await waitForZip(page, true, 'initial Border A+B batch is current');

    const initialSize = await page.evaluate("document.querySelector('input[type=range]').value");
    await selectSource(page, 1);
    await page.setInput('input[type=range]', String(Number(initialSize) + 5));
    const previousBorderJobs = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length");
    await page.click('[data-testid=generate-selected]');
    const secondJobId = await submitJobId(page, '/white-border', previousBorderJobs);
    await waitForJobCompletion(page, secondJobId);
    await waitForZip(page, true, 'the regenerated Border output is current');

    await selectSource(page, 0);
    await waitForZip(page, false, 'the old Border A+B ZIP is disabled after selected B is regenerated');
    assert.equal(await page.evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true,
        'A stale Border standalone output is disabled for the changed global Border setting.');
    await selectSource(page, 1);
    assert.equal(await page.evaluate("document.querySelector('[data-testid=generated-download]').disabled"), false,
        'B standalone output remains current.');

    await page.setInput('input[type=range]', initialSize);
    await selectSource(page, 0);
    await waitForZip(page, true, 'restoring Border settings restores the original batch ZIP');
    await selectSource(page, 1);
    assert.equal(await page.evaluate("document.querySelector('[data-testid=generated-download]').disabled"), true,
        'The single B result is independently marked stale after settings are reverted.');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed Border batch freshness, selected regeneration, restoration, and independent artifact status.');
}

async function scenarioRemovalDuringBatchCompletion(page) {
    await openWorkspaceWithDuplicateNames(page, 'metadata');
    await page.click('[data-testid=generate-all]');
    const initialJobId = await submitJobId(page, '/process-images');
    await waitForJobCompletion(page, initialJobId);
    await waitForZip(page, true, 'initial batch is ready before the completion race');

    await page.evaluate(`(() => {
        const previousFetch = window.fetch;
        const state = { started: false, ready: false, release: null, previousFetch };
        window.__batchCompletionHold = state;
        window.fetch = async (input, init) => {
            const url = typeof input === 'string' ? input : input.url;
            const response = await previousFetch(input, init);
            if (url === '/process-images') {
                const job = await response.json();
                if (job.status === 'succeeded') job.status = 'running';
                return new Response(JSON.stringify(job), {
                    status: response.status,
                    headers: { 'Content-Type': 'application/json' },
                });
            }
            if (url.startsWith('/api/jobs/') && !state.started) {
                const job = await response.clone().json();
                if (job.status === 'succeeded') {
                    state.started = true;
                    state.ready = true;
                    await new Promise(resolve => { state.release = resolve; });
                }
            }
            return response;
        };
    })()`);
    const previousBatches = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/process-images').length");
    await page.click('[data-testid=generate-all]');
    const pendingJobId = await submitJobId(page, '/process-images', previousBatches);
    await page.until(() => page.evaluate('window.__batchCompletionHold?.ready'), 'held successful job response before client completion');

    await page.evaluate(`(() => {
        const buttons = document.querySelectorAll('button[aria-label="Remove ${duplicateName}"]');
        buttons[1]?.click();
    })()`);
    await page.until(() => page.evaluate(`document.querySelectorAll('button[aria-label="Select ${duplicateName}"]').length === 1`), 'remove B while its batch is completing');
    await page.evaluate('window.__batchCompletionHold.release()');
    await page.until(
        () => page.evaluate(`document.querySelector('.preview-panel img')?.getAttribute('src')?.includes(${JSON.stringify(`/${pendingJobId}/`)})`),
        'the client applies the completed job after the held response is released',
    );
    await waitForJobCompletion(page, pendingJobId);
    await waitForZip(page, false, 'completion snapshot fails closed for B removed during processing');
    await page.evaluate('window.fetch = window.__batchCompletionHold.previousFetch');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log('Passed removal-during-completion case: a missing submitted member keeps the completed A+B ZIP disabled.');
}

module.exports = {
    scenarioMetadataBatchFreshness,
    scenarioBorderBatchFreshness,
    scenarioRemovalDuringBatchCompletion,
};
