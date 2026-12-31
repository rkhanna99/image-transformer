'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { openHome } = require('./harness.cjs');
const { makeHighColorPngFixture, makeTinyPngFixture } = require('./workspace.cjs');

const printButton = 'button[title="3D print view"]';
const closeButton = 'button[aria-label="Close 3D print view"]';

async function installControlledImages(page) {
    await page.evaluate(`(() => {
        const sourceDescriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
        const originalDrawImage = CanvasRenderingContext2D.prototype.drawImage;
        const records = [];
        window.__printProbe = { records, drawCount: 0, originalImage: window.Image, originalDrawImage };
        CanvasRenderingContext2D.prototype.drawImage = function (...args) {
            window.__printProbe.drawCount += 1;
            return originalDrawImage.apply(this, args);
        };
        window.Image = function ControlledImage() {
            const image = document.createElement('img');
            let source = '';
            let loadHandler = null;
            let errorHandler = null;
            const record = {
                image,
                get source() { return source; },
                lastLoad: null,
                lastError: null,
                deliverLoad() {
                    const callback = record.lastLoad;
                    if (callback) callback.call(image, new Event('load'));
                },
                deliverError() {
                    const callback = record.lastError;
                    if (callback) callback.call(image, new Event('error'));
                },
            };
            Object.defineProperties(image, {
                src: {
                    configurable: true,
                    get: () => source,
                    set: value => {
                        source = String(value);
                        sourceDescriptor.set.call(image, source);
                    },
                },
                onload: {
                    configurable: true,
                    get: () => loadHandler,
                    set: value => {
                        loadHandler = value;
                        if (value) record.lastLoad = value;
                    },
                },
                onerror: {
                    configurable: true,
                    get: () => errorHandler,
                    set: value => {
                        errorHandler = value;
                        if (value) record.lastError = value;
                    },
                },
            });
            records.push(record);
            return image;
        };
    })()`);
}

async function restoreControlledImages(page) {
    await page.evaluate(`(() => {
        const probe = window.__printProbe;
        if (!probe) return;
        window.Image = probe.originalImage;
        CanvasRenderingContext2D.prototype.drawImage = probe.originalDrawImage;
        delete window.__printProbe;
    })()`);
}

async function controlledImageCount(page) {
    return page.evaluate('window.__printProbe.records.length');
}

async function loadControlledImage(page, index) {
    await page.until(
        () => page.evaluate(`(() => {
            const image = window.__printProbe?.records[${index}]?.image;
            return !!image && image.complete && image.naturalWidth > 0;
        })()`),
        `controlled print image ${index} decode`,
    );
    await page.evaluate(`window.__printProbe.records[${index}].deliverLoad()`);
}

async function failControlledImage(page, index) {
    await page.evaluate(`window.__printProbe.records[${index}].deliverError()`);
}

async function pressTab(page, shift = false) {
    const modifiers = shift ? 8 : 0;
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyDown',
        key: 'Tab',
        code: 'Tab',
        windowsVirtualKeyCode: 9,
        modifiers,
    });
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyUp',
        key: 'Tab',
        code: 'Tab',
        windowsVirtualKeyCode: 9,
        modifiers,
    });
}

async function pressEscape(page) {
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyDown',
        key: 'Escape',
        code: 'Escape',
        windowsVirtualKeyCode: 27,
    });
    await page.rpc('Input.dispatchKeyEvent', {
        type: 'keyUp',
        key: 'Escape',
        code: 'Escape',
        windowsVirtualKeyCode: 27,
    });
}

async function scenarioPrintQrLifecycle(page) {
    await openHome(page);
    await installControlledImages(page);
    try {
        await page.click('[data-testid=tool-card-qrcode]');
        await page.until(() => page.evaluate("location.pathname === '/qr-code' && !!document.querySelector('[data-testid=qr-url]')"), 'QR workspace');
        await page.evaluate(`(() => {
            window.__printPreviousFetch = window.fetch;
            window.__printReleaseQr = null;
            window.__printQrHeld = false;
            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;
                if (url === '/api/qr-code' && !window.__printQrHeld) {
                    window.__printQrHeld = true;
                    await new Promise(resolve => { window.__printReleaseQr = resolve; });
                }
                return window.__printPreviousFetch(input, init);
            };
        })()`);
        await page.setText('[data-testid=qr-url]', 'https://example.com/print-view?edition=7');
        await page.until(() => page.evaluate('window.__printQrHeld'), 'held QR preview request');
        assert.equal(await page.evaluate(`!!document.querySelector(${JSON.stringify(printButton)})`), false, 'A pending QR draft cannot open print view.');
        await page.evaluate('window.__printReleaseQr()');
        await page.until(() => page.evaluate("!!document.querySelector('img[alt=\"Generated QR code\"]') && !document.querySelector('[data-testid=qr-generate]').disabled"), 'current QR preview');
        assert.equal(await page.evaluate(`!!document.querySelector(${JSON.stringify(printButton)})`), false, 'An unpromoted live QR preview cannot open print view.');

        const heldImages = await controlledImageCount(page);
        for (let index = 0; index < heldImages; index += 1) await loadControlledImage(page, index);
        assert.equal(await page.evaluate('window.__printProbe.drawCount'), 0, 'A closed print view performs zero canvas draws.');

        await page.click('[data-testid=qr-generate]');
        await page.until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(printButton)})`), 'promoted QR print action');
        assert.equal(await controlledImageCount(page), heldImages, 'Promotion alone does not load a print image.');
        await page.click(printButton);
        await page.until(() => page.evaluate("!!document.querySelector('[role=dialog][aria-modal=true][aria-labelledby=print-dialog-title]')"), 'named print dialog');
        assert.equal(await page.evaluate('document.activeElement?.getAttribute("aria-label")'), 'Close 3D print view', 'Focus enters the named dialog at its close control.');
        assert(await page.evaluate("document.querySelector('[role=status]')?.textContent.includes('Loading')"), 'The modal announces image loading.');
        await pressTab(page);
        assert.equal(await page.evaluate('document.activeElement?.getAttribute("aria-label")'), 'Close 3D print view', 'Tab stays inside the dialog while only its close control is available.');
        await pressTab(page, true);
        assert.equal(await page.evaluate('document.activeElement?.getAttribute("aria-label")'), 'Close 3D print view', 'Shift+Tab stays inside the dialog.');
        assert.equal(await controlledImageCount(page), heldImages + 1, 'The mounted dialog owns its image load.');
        await failControlledImage(page, heldImages);
        await page.until(() => page.evaluate("document.querySelector('[role=alert]')?.textContent.includes('could not be loaded')"), 'blocked print image message');
        await page.click(closeButton);
        await page.until(() => page.evaluate(`!document.querySelector('[role=dialog]') && document.activeElement?.matches(${JSON.stringify(printButton)})`), 'close and return focus to print action');

        await page.click(printButton);
        const firstDialogImage = heldImages + 1;
        await page.until(() => page.evaluate(`window.__printProbe.records.length === ${firstDialogImage + 1}`), 'reopened print image');
        await loadControlledImage(page, firstDialogImage);
        await page.until(() => page.evaluate("document.body.innerText.includes('Drag to rotate')"), 'loaded 3D inspector');

        await page.setText('[data-testid=qr-url]', 'https://example.net/print-view?edition=8');
        await page.until(() => page.evaluate(`!document.querySelector('[role=dialog]') && !document.querySelector(${JSON.stringify(printButton)})`), 'print dialog closes when QR result becomes stale');
        await page.click('[data-testid=qr-generate]');
        await page.until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(printButton)}) && document.querySelector('img[alt="Generated QR code"]')?.src.includes('data:image/')`), 'promoted replacement QR result');
        await page.click(printButton);
        const replacementImage = firstDialogImage + 1;
        await page.until(() => page.evaluate(`window.__printProbe.records.length === ${replacementImage + 1}`), 'replacement dialog image');
        await loadControlledImage(page, replacementImage);
        await page.until(() => page.evaluate("document.body.innerText.includes('Drag to rotate')"), 'replacement 3D inspector');
        await page.evaluate(`window.__printProbe.records[${firstDialogImage}].deliverError()`);
        await page.delay(50);
        assert(await page.evaluate("document.body.innerText.includes('Drag to rotate')"), 'A late error from the obsolete image cannot clear the current inspector canvas.');
        await page.evaluate(`(() => {
            const control = Array.from(document.querySelectorAll('[role=dialog] button')).find(button => button.textContent.trim() === 'Pause');
            control?.focus();
            control?.click();
        })()`);
        await pressTab(page);
        assert.equal(await page.evaluate('document.activeElement?.getAttribute("aria-label")'), 'Close 3D print view', 'Tab wraps from the inspector controls to close.');
        await pressTab(page, true);
        assert.equal(await page.evaluate('document.activeElement?.textContent.trim()'), 'Orbit', 'Shift+Tab wraps from close to the inspector controls.');
        await pressEscape(page);
        await page.until(() => page.evaluate(`!document.querySelector('[role=dialog]') && document.activeElement?.matches(${JSON.stringify(printButton)})`), 'Escape closes after inspector interaction and restores focus');
        await page.evaluate(`window.fetch = window.__printPreviousFetch; delete window.__printPreviousFetch;`);
    } finally {
        await restoreControlledImages(page);
        await page.evaluate(`(() => { if (window.__printPreviousFetch) window.fetch = window.__printPreviousFetch; delete window.__printPreviousFetch; })()`);
    }
}

async function scenarioSavedPrintResult(page) {
    await openHome(page);
    const firstPath = path.join(page.temporaryRoot, 'print-saved-one.png');
    const secondPath = path.join(page.temporaryRoot, 'print-saved-two.png');
    fs.writeFileSync(firstPath, makeTinyPngFixture());
    fs.writeFileSync(secondPath, makeHighColorPngFixture());
    await page.click('[data-testid=tool-card-border]');
    await page.until(() => page.evaluate("location.pathname === '/border' && !!document.querySelector('[data-testid=dock-file-input]')"), 'Border workspace');
    await page.setFiles([firstPath, secondPath]);
    await page.until(() => page.evaluate("document.querySelectorAll('button[aria-label^=\"Select print-saved-\"]').length === 2"), 'two synthetic Border sources');
    await page.click('[data-testid=generate-all]');
    await page.until(() => page.evaluate("!!document.querySelector('a[href^=\"/results/\"]')"), 'saved link for generated Border outputs', { timeoutMs: 30000, pollMs: 100 });
    const savedHref = await page.evaluate("document.querySelector('a[href^=\"/results/\"]')?.getAttribute('href') || ''");
    assert(savedHref.startsWith('/results/'), 'The synthetic job exposes its saved results link.');
    await page.navigate(savedHref);
    await page.until(() => page.evaluate(`location.pathname === ${JSON.stringify(savedHref)} && document.body.innerText.includes('Job outputs') && !!document.querySelector('.preview-panel img')`), 'saved generated result');
    await page.until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(printButton)})`), 'saved result print action');
    const initialImage = await page.evaluate("document.querySelector('.preview-panel img')?.getAttribute('src') || ''");
    assert(initialImage, 'A successful saved output is eligible for print view.');

    await page.evaluate(`(() => {
        const original = HTMLCanvasElement.prototype.getContext;
        window.__printOriginalGetContext = original;
        HTMLCanvasElement.prototype.getContext = function (type, ...args) {
            if (type === 'webgl' || type === 'webgl2' || type === 'experimental-webgl') return null;
            return original.call(this, type, ...args);
        };
    })()`);
    try {
        await page.evaluate(`document.querySelector(${JSON.stringify(printButton)}).focus()`);
        await page.click(printButton);
        await page.until(() => page.evaluate("!!document.querySelector('[role=dialog][aria-modal=true][aria-labelledby=print-dialog-title]')"), 'saved result print dialog');
        await page.until(() => page.evaluate("document.body.innerText.includes('3D preview is unavailable in this browser')"), 'WebGL fallback');
        await page.evaluate(`(() => document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true })))()`);
        await page.delay(50);
        assert.equal(await page.evaluate("document.querySelector('.preview-panel img')?.getAttribute('src') || ''"), initialImage, 'Arrow keys inside the modal do not change the saved output behind it.');
        await pressTab(page);
        assert.equal(await page.evaluate('document.activeElement?.getAttribute("aria-label")'), 'Close 3D print view', 'Tab remains contained in the fallback dialog.');
        await pressTab(page, true);
        assert.equal(await page.evaluate('document.activeElement?.getAttribute("aria-label")'), 'Close 3D print view', 'Shift+Tab remains contained in the fallback dialog.');
        await page.click(closeButton);
        await page.until(() => page.evaluate(`!document.querySelector('[role=dialog]') && document.activeElement?.matches(${JSON.stringify(printButton)})`), 'saved result close restores focus');
    } finally {
        await page.evaluate(`(() => {
            if (window.__printOriginalGetContext) HTMLCanvasElement.prototype.getContext = window.__printOriginalGetContext;
            delete window.__printOriginalGetContext;
        })()`);
    }
}

module.exports = {
    scenarioPrintQrLifecycle,
    scenarioSavedPrintResult,
};
