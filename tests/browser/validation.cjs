'use strict';

const assert = require('node:assert/strict');
const { restorePageInterceptors } = require('./harness.cjs');
const { openMetadataWithSource, uploadSource } = require('./workspace.cjs');

async function scenarioValidation(page) {
    const { click, setInput, evaluate, until, delay, temporaryRoot, browserErrors } = page;
    try {
        await openMetadataWithSource(page, temporaryRoot, 'validation-primary.png');
        const initialMetadataPreview = await evaluate("window.toolkitRequests.findLast(request => request.url === '/api/previews/metadata')");
        assert.equal(initialMetadataPreview.status, 200, 'Metadata previews allow drafts with no address or coordinates.');
        assert.equal(initialMetadataPreview.payload.settings.address, '');
        assert.equal(initialMetadataPreview.payload.settings.latitude, '');
        assert.equal(initialMetadataPreview.payload.settings.longitude, '');
        assert.equal(initialMetadataPreview.payload.settings.aspectRatio, 'DEFAULT', 'The Default draft uses the explicit wire sentinel.');

        const metadataRatioInput = 'input[data-testid=metadata-ratio-custom]';
        await setInput('select[data-testid=metadata-ratio-select]', 'Custom');
        await until(
            () => evaluate(`document.querySelector(${JSON.stringify(metadataRatioInput)})?.value === '21:9'`),
            'Metadata Custom ratio starts at the established 21:9 value',
        );
        await until(
            () => evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.payload?.settings?.customAspectRatio === '21:9')"),
            'valid Metadata Custom preview',
        );

        await setInput(metadataRatioInput, '1:1');
        await until(
            () => evaluate(`document.querySelector(${JSON.stringify(metadataRatioInput)})?.value === '1:1'`),
            'custom ratio input remains available at a preset prefix',
        );
        await until(
            () => evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.aspectRatio === '1:1')"),
            'Metadata preset prefix preview',
        );
        assert.equal(await evaluate(`!!document.querySelector(${JSON.stringify(metadataRatioInput)})`), true, 'The custom editor stays mounted while the ratio is still being typed.');

        await setInput(metadataRatioInput, '1:10');
        await until(
            () => evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.aspectRatio === 'Custom' && request.payload?.settings?.customAspectRatio === '1:10')"),
            'valid custom Metadata preview and explicit Custom encoding',
        );
        const metadataPreviewCountBeforeIncomplete = await evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length");
        await setInput(metadataRatioInput, '1:');
        await until(
            () => evaluate("document.querySelector('[data-testid=metadata-ratio-select]')?.getAttribute('aria-invalid') === 'true' && document.querySelector('[data-testid=generate-selected]')?.disabled"),
            'incomplete Metadata ratio feedback and disabled Generate',
        );
        assert.match(await evaluate("document.querySelector('[data-testid=metadata-ratio-validation]')?.textContent || ''"), /positive W:H/);

        await page.rpc('Emulation.setEmulatedMedia', {
            features: [{ name: 'prefers-color-scheme', value: 'light' }],
        });
        const readHintColors = () => evaluate(`(() => {
            const hint = document.querySelector('[data-testid=metadata-ratio-validation]');
            const foreground = getComputedStyle(hint).color;
            const background = getComputedStyle(hint.closest('.card')).backgroundColor;
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = 1;
            const context = canvas.getContext('2d');
            const luminance = color => {
                context.clearRect(0, 0, 1, 1);
                context.fillStyle = color;
                context.fillRect(0, 0, 1, 1);
                const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
                const linear = [red, green, blue].map(channel => {
                    const value = channel / 255;
                    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
                });
                return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
            };
            const values = [luminance(foreground), luminance(background)].sort((left, right) => right - left);
            return {
                foreground,
                contrast: (values[0] + 0.05) / (values[1] + 0.05),
                appDark: hint.closest('.dark') !== null,
                deviceDark: matchMedia('(prefers-color-scheme: dark)').matches,
            };
        })()`);
        let appDark = false;
        try {
            const lightHint = await readHintColors();
            assert.equal(lightHint.appDark, false, 'The app begins in its light theme.');
            assert.equal(lightHint.deviceDark, false, 'The device preference stays light.');
            assert(lightHint.contrast >= 4.5, `The ratio hint is readable in the light app theme (${lightHint.contrast.toFixed(2)}:1).`);

            await click('[data-testid=theme-toggle]');
            appDark = true;
            const darkHint = await readHintColors();
            assert.equal(darkHint.appDark, true, 'The app toggle selected its dark theme.');
            assert.equal(darkHint.deviceDark, false, 'The device preference remains light in the dark app theme.');
            assert(darkHint.contrast >= 4.5, `The ratio hint is readable in the dark app theme (${darkHint.contrast.toFixed(2)}:1).`);
            assert.notEqual(darkHint.foreground, lightHint.foreground, 'The ratio hint follows the app theme instead of the device preference.');
        } finally {
            if (appDark) await click('[data-testid=theme-toggle]');
            await page.rpc('Emulation.setEmulatedMedia', { features: [] });
        }
        await delay(350);
        assert.equal(
            await evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length"),
            metadataPreviewCountBeforeIncomplete,
            'An incomplete Metadata ratio sends no preview request.',
        );
        assert.equal(await evaluate("document.querySelector('.preview-panel img')?.alt"), 'validation-primary.png', 'An incomplete ratio clears the stale rendered preview.');

        await setInput(metadataRatioInput, '1:10');
        await until(
            () => evaluate("document.querySelector('.preview-panel img')?.alt === 'Backend generated preview'"),
            'cached Metadata preview restoration after a valid ratio is restored',
        );
        assert.equal(
            await evaluate("window.toolkitRequests.filter(request => request.url === '/api/previews/metadata').length"),
            metadataPreviewCountBeforeIncomplete,
            'Returning to a valid ratio reuses the retained preview cache.',
        );

        await uploadSource(page, temporaryRoot, 'validation-hidden.png');
        await until(
            () => evaluate("!!document.querySelector('button[aria-label=\"Select validation-hidden.png\"]')"),
            'second synthetic Metadata source',
        );
        await click('button[title="Next image"]');
        await until(
            () => evaluate("document.querySelector('[data-testid=metadata-title]')?.value === 'validation-hidden'"),
            'hidden-batch Metadata source selected',
        );
        await setInput('[data-testid=metadata-address]', 'Synthetic address that must not be resolved');
        await until(
            () => evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.address === 'Synthetic address that must not be resolved')"),
            'hidden-batch Metadata draft preview before ratio validation',
        );
        await setInput('select[data-testid=metadata-ratio-select]', 'Custom');
        await until(
            () => evaluate("window.toolkitRequests.some(request => request.url === '/api/previews/metadata' && request.done && request.status === 200 && request.payload?.settings?.customAspectRatio === '21:9')"),
            'hidden-batch source Custom ratio preview',
        );
        await setInput(metadataRatioInput, '4:');
        await until(
            () => evaluate("document.querySelector('[data-testid=metadata-ratio-select]')?.getAttribute('aria-invalid') === 'true'"),
            'hidden-batch source has an incomplete ratio',
        );
        await click('button[title="Previous image"]');
        await until(
            () => evaluate("document.querySelector('[data-testid=metadata-title]')?.value === 'validation-primary'"),
            'valid Metadata source selected before batch Generate',
        );
        assert.equal(await evaluate("document.querySelector('[data-testid=generate-all]')?.disabled"), false, 'The selected source remains valid for an all-images action.');
        const countsBeforeBatch = await evaluate(`({
            stage: window.toolkitRequests.filter(request => request.url === '/api/preview-sources').length,
            lookup: window.toolkitRequests.filter(request => request.url === '/api/location/resolve').length,
            export: window.toolkitRequests.filter(request => request.url === '/process-image' || request.url === '/process-images').length,
        })`);
        await click('[data-testid=generate-all]');
        await until(
            () => evaluate("document.body.innerText.includes('positive W:H')"),
            'batch Generate reports the hidden invalid ratio',
        );
        assert.deepEqual(await evaluate(`({
            stage: window.toolkitRequests.filter(request => request.url === '/api/preview-sources').length,
            lookup: window.toolkitRequests.filter(request => request.url === '/api/location/resolve').length,
            export: window.toolkitRequests.filter(request => request.url === '/process-image' || request.url === '/process-images').length,
        })`), countsBeforeBatch, 'A hidden invalid batch draft triggers no registration, address lookup, or export request.');

        await click('[data-testid=nav-border]');
        await until(() => evaluate("location.pathname === '/border' && !!document.querySelector('[data-testid=border-live-preview]')"), 'Border workspace with local geometry');
        const borderRatioInput = 'input[data-testid=border-ratio-custom]';
        const borderRequestCount = await evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length");
        await setInput('select[data-testid=border-ratio-select]', 'Custom');
        await until(() => evaluate(`document.querySelector(${JSON.stringify(borderRatioInput)})?.value === '21:9'`), 'Border Custom ratio starts at 21:9');
        await setInput(borderRatioInput, '0:5');
        await until(
            () => evaluate("document.querySelector('[data-testid=border-ratio-select]')?.getAttribute('aria-invalid') === 'true' && document.querySelector('[data-testid=generate-selected]')?.disabled"),
            'zero Border ratio feedback and disabled Generate',
        );
        assert.equal(await evaluate("!!document.querySelector('[data-testid=border-live-preview]')"), false, 'An invalid Border ratio never substitutes Default geometry.');
        await setInput(borderRatioInput, '100001:1');
        await until(() => evaluate("document.querySelector('[data-testid=border-ratio-select]')?.getAttribute('aria-invalid') === 'true'"), 'oversized Border ratio is rejected');
        await setInput(borderRatioInput, '100000:1');
        await until(() => evaluate("document.querySelector('[data-testid=border-ratio-select]')?.getAttribute('aria-invalid') === 'false'"), 'maximum positive Border ratio is accepted');
        await setInput(borderRatioInput, '7:8');
        await until(
            () => evaluate("!!document.querySelector('[data-testid=border-live-preview]') && !document.querySelector('[data-testid=generate-selected]').disabled"),
            'valid custom Border recovery',
        );
        await delay(250);
        assert.equal(await evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length"), borderRequestCount, 'Border ratio edits remain local and invalid drafts submit no export.');

        await click('[data-testid=nav-qrcode]');
        await until(() => evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-url]')"), 'QR workspace');
        const qrRequestCount = await evaluate("window.toolkitRequests.filter(request => request.url === '/api/qr-code').length");
        for (const invalidUrl of ['https:example.org', 'https://@example.org', 'https://:@example.org']) {
            await setInput('[data-testid=qr-url]', invalidUrl);
            await until(
                () => evaluate("document.querySelector('[role=alert]')?.textContent.includes('absolute HTTP(S) URL')"),
                `QR invalid URL feedback for ${invalidUrl}`,
            );
            await delay(300);
            assert.equal(await evaluate("document.querySelector('[data-testid=qr-generate]')?.disabled"), true, `Generate stays disabled for ${invalidUrl}.`);
            assert.match(await evaluate("document.querySelector('[role=alert]')?.textContent || ''"), /absolute HTTP\(S\) URL/);
        }
        assert.equal(await evaluate("window.toolkitRequests.filter(request => request.url === '/api/qr-code').length"), qrRequestCount, 'Bare schemes and empty URL credentials schedule no QR request.');

        const validUrl = 'HTTPS://[2001:db8::1]/CasePath?Query=Keep#Frag';
        await setInput('[data-testid=qr-url]', validUrl);
        const validQrRequest = await until(
            () => evaluate("window.toolkitRequests.findLast(request => request.url === '/api/qr-code' && request.done && request.status === 200) || null"),
            'valid IPv6 QR destination',
        );
        assert.equal(validQrRequest.form.url, validUrl, 'A valid IPv6 URL retains its original case, query, and fragment in the request.');
        assert.equal(browserErrors.length, 0, JSON.stringify(browserErrors));
        console.log('Passed Metadata and Border ratio draft boundaries, Metadata batch admission, preview cache recovery, and QR authority validation.');
    } finally {
        await restorePageInterceptors(page);
    }
}

module.exports = { scenarioValidation };
