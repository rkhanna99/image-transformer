'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { openHome } = require('./harness.cjs');

const projectRoot = path.resolve(__dirname, '../..');
const vectors = JSON.parse(
    fs.readFileSync(path.join(projectRoot, 'tests/fixtures/border_geometry.json'), 'utf8'),
).vectors;

const createPngScript = String.raw`
from PIL import Image
import sys

output_path, width, height = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
image = Image.new('RGB', (width, height))
for y in range(height):
    for x in range(width):
        image.putpixel((x, y), (x * 11 % 256, y * 13 % 256, (x + y) * 7 % 256))
image.putpixel((0, 0), (255, 0, 0))
image.save(output_path, format='PNG')
`;

const createRotatedJpegScript = String.raw`
from PIL import Image
import sys

output_path, width, height, orientation = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
image = Image.new('RGB', (width, height))
for y in range(height):
    for x in range(width):
        image.putpixel((x, y), (x * 11 % 256, y * 13 % 256, (x + y) * 7 % 256))
image.putpixel((0, 0), (255, 0, 0))
exif = Image.Exif()
exif[274] = orientation
image.save(output_path, format='JPEG', quality=95, exif=exif)
`;

const compareOutputScript = String.raw`
from PIL import Image, ImageChops, ImageOps
import json, sys, zipfile

def assert_output(source_path, output_bytes, vector):
    with Image.open(source_path) as source:
        expected_photo = ImageOps.exif_transpose(source).convert('RGB')
    with Image.open(__import__('io').BytesIO(output_bytes)) as output:
        output.load()
        actual = output.convert('RGB')
        if output.format != 'PNG':
            raise AssertionError('Border output is not a lossless PNG')
    x, y, width, height = vector['photo_bounds']
    if list(actual.size) != vector['output_size']:
        raise AssertionError('Border output dimensions differ from the shared geometry vector')
    expected = Image.new('RGB', tuple(vector['output_size']), 'white')
    expected.paste(expected_photo, (x, y))
    if ImageChops.difference(actual, expected).getbbox() is not None:
        raise AssertionError('Border output changed source pixels or its white surround')

fixture_path, selected_source, selected_output, selected_vector_name, archive_path, batch_json = sys.argv[1:]
vectors = {item['name']: item for item in json.load(open(fixture_path))['vectors']}
assert_output(selected_source, open(selected_output, 'rb').read(), vectors[selected_vector_name])
batch = json.loads(batch_json)
with zipfile.ZipFile(archive_path) as archive:
    names = archive.namelist()
    if len(names) != len(batch) or set(names) != {item['output_filename'] for item in batch}:
        raise AssertionError('Batch ZIP does not contain exactly the submitted lossless outputs')
    for item in batch:
        assert_output(
            item['source_path'],
            archive.read(item['output_filename']),
            vectors[item['vector_name']],
        )
`;

function createSource(temporaryRoot, vector) {
    const fixtureRoot = path.join(temporaryRoot, 'border-geometry-fixtures');
    fs.mkdirSync(fixtureRoot, { recursive: true });
    const rotated = vector.exif_orientation !== undefined;
    const fileName = `${vector.name}.${rotated ? 'jpg' : 'png'}`;
    const sourcePath = path.join(fixtureRoot, fileName);
    const [width, height] = rotated ? vector.source_size : vector.oriented_size;
    const generated = spawnSync(
        process.env.PYTHON || 'python',
        [
            '-c',
            rotated ? createRotatedJpegScript : createPngScript,
            sourcePath,
            String(width),
            String(height),
            ...(rotated ? [String(vector.exif_orientation)] : []),
        ],
        { cwd: projectRoot, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' },
    );
    assert.equal(generated.status, 0, 'The synthetic PNG source is created.');
    return { fileName, sourcePath };
}

async function selectSource(page, fileName) {
    const selector = `button[aria-label=${JSON.stringify(`Select ${fileName}`)}]`;
    await page.evaluate(`document.querySelector(${JSON.stringify(selector)})?.click()`);
    await page.until(
        () => page.evaluate(`document.querySelector(${JSON.stringify(selector)})?.parentElement?.className.includes('scale-105') || false`),
        'selected synthetic Border source',
    );
}

async function setVectorSettings(page, vector) {
    const before = await page.evaluate('toolkitRequests.length');
    const availableRatios = await page.evaluate(
        "Array.from(document.querySelector('select.field')?.options || [], option => option.value)",
    );
    if (availableRatios.includes(vector.ratio)) {
        await page.setInput('select.field', vector.ratio);
    } else {
        assert(availableRatios.includes('Custom'), 'A custom ratio can be entered through its visible option.');
        await page.setInput('select.field', 'Custom');
        await page.setInput('input[placeholder*="W:H"]', vector.ratio);
    }
    await page.setInput('input[type=range]', String(vector.border_percent));
    const expectedSize = `${vector.output_size[0]}x${vector.output_size[1]}`;
    const expectedBounds = vector.photo_bounds.join(',');
    await page.until(
        () => page.evaluate(`(() => {
            const frame = document.querySelector('[data-testid=border-live-preview]');
            return frame?.getAttribute('data-output-size') === ${JSON.stringify(expectedSize)}
                && frame?.getAttribute('data-photo-bounds') === ${JSON.stringify(expectedBounds)};
        })()`),
        `shared Border geometry vector ${vector.name}`,
    );
    if (vector.exif_orientation !== undefined) {
        const naturalSize = await page.evaluate(`(() => {
            const image = document.querySelector('[data-testid=border-live-preview] img');
            return [image?.naturalWidth || 0, image?.naturalHeight || 0];
        })()`);
        assert.deepEqual(naturalSize, vector.oriented_size, 'The browser uses EXIF-oriented native dimensions.');
    }
    assert.equal(await page.evaluate('toolkitRequests.length'), before, 'Border ratio and slider edits remain local.');
}

async function waitForJob(page, requestCount) {
    const jobId = await page.until(
        () => page.evaluate(`(() => {
            const requests = window.toolkitRequests.filter(request => request.url === '/white-border');
            return requests.length > ${requestCount} ? requests.at(-1).response?.id || '' : '';
        })()`),
        'accepted Border export',
    );
    return page.until(async () => {
        const response = await fetch(new URL(`/api/jobs/${jobId}`, page.origin));
        if (!response.ok) return null;
        const job = await response.json();
        return job.status === 'succeeded' ? job : null;
    }, 'completed Border export');
}

async function installDownloadCapture(page) {
    await page.evaluate(`(() => {
        window.__borderGeometryDownloads = [];
        window.__borderGeometryNativeClick = HTMLAnchorElement.prototype.click;
        HTMLAnchorElement.prototype.click = function() {
            window.__borderGeometryDownloads.push({ href: this.href, filename: this.download });
        };
    })()`);
}

async function fetchCapturedDownload(page, buttonSelector, temporaryRoot, fileName) {
    await page.click(buttonSelector);
    const captured = await page.until(
        () => page.evaluate('window.__borderGeometryDownloads.at(-1) || null'),
        'captured Border download link',
    );
    const response = await fetch(captured.href);
    assert.equal(response.status, 200, 'The generated Border artifact is downloadable.');
    const bytes = Buffer.from(await response.arrayBuffer());
    const outputPath = path.join(temporaryRoot, fileName);
    fs.writeFileSync(outputPath, bytes);
    return { captured, outputPath, contentType: response.headers.get('content-type') };
}

async function scenarioBorderGeometry(page) {
    const batchVectors = vectors.filter(vector => vector.batch_export);
    assert.equal(batchVectors.length, 2, 'The vector set includes a two-member batch export.');
    await openHome(page);
    await page.click('[data-testid=tool-card-border]');
    await page.until(
        () => page.evaluate("location.pathname === '/border' && !!document.querySelector('[data-testid=dock-file-input]')"),
        'Border workspace',
    );

    const sources = new Map();
    for (const vector of vectors) {
        const source = createSource(page.temporaryRoot, vector);
        sources.set(vector.name, source);
        await page.setFiles([source.sourcePath]);
        await page.until(
            () => page.evaluate(`!!document.querySelector(${JSON.stringify(`button[aria-label="Select ${source.fileName}"]`)})`),
            `intake for ${vector.name}`,
        );
        await selectSource(page, source.fileName);
        await setVectorSettings(page, vector);
        if (!vector.batch_export) {
            await page.evaluate(`document.querySelector(${JSON.stringify(`button[aria-label="Remove ${source.fileName}"]`)})?.click()`);
            await page.until(
                () => page.evaluate(`!document.querySelector(${JSON.stringify(`button[aria-label="Select ${source.fileName}"]`)})`),
                `removal of ${vector.name}`,
            );
        }
    }

    const selectedVector = batchVectors[0];
    await selectSource(page, sources.get(selectedVector.name).fileName);
    await setVectorSettings(page, selectedVector);
    await installDownloadCapture(page);
    let requestCount = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length");
    await page.click('[data-testid=generate-selected]');
    const selectedJob = await waitForJob(page, requestCount);
    assert.equal(selectedJob.outputs.length, 1, 'Generate selected produces one Border artifact.');
    await page.until(
        () => page.evaluate("!!document.querySelector('[data-testid=generated-download]') && !document.querySelector('[data-testid=generated-download]').disabled"),
        'selected Border artifact button',
    );
    const selectedDownload = await fetchCapturedDownload(page, '[data-testid=generated-download]', page.temporaryRoot, 'selected-border.png');
    assert.match(selectedDownload.contentType, /^image\/png/);

    requestCount = await page.evaluate("window.toolkitRequests.filter(request => request.url === '/white-border').length");
    await page.click('[data-testid=generate-all]');
    const batchJob = await waitForJob(page, requestCount);
    assert.equal(batchJob.outputs.length, batchVectors.length, 'Generate all includes both synthetic Border sources.');
    await page.until(
        () => page.evaluate("!!document.querySelector('[data-testid=job-zip]') && !document.querySelector('[data-testid=job-zip]').disabled"),
        'completed Border batch ZIP button',
    );
    const batchMembers = batchJob.outputs.map(output => {
        const source = sources.get(batchVectors.find(vector => `${vector.name}.png` === output.input_filename)?.name);
        assert(source, 'Each batch member maps to a synthetic shared-vector source.');
        const vector = batchVectors.find(item => `${item.name}.png` === output.input_filename);
        return { output_filename: output.output_filename, source_path: source.sourcePath, vector_name: vector.name };
    });
    const zipDownload = await fetchCapturedDownload(page, '[data-testid=job-zip]', page.temporaryRoot, 'border-batch.zip');
    assert.match(zipDownload.contentType, /zip/);

    const checked = spawnSync(
        process.env.PYTHON || 'python',
        [
            '-c', compareOutputScript,
            path.join(projectRoot, 'tests/fixtures/border_geometry.json'),
            sources.get(selectedVector.name).sourcePath,
            selectedDownload.outputPath,
            selectedVector.name,
            zipDownload.outputPath,
            JSON.stringify(batchMembers),
        ],
        { cwd: projectRoot, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, encoding: 'utf8' },
    );
    assert.equal(checked.status, 0, 'Selected and batch lossless outputs match their native source pixels and shared geometry vectors.');
    assert.equal(page.browserErrors.length, 0, JSON.stringify(page.browserErrors));
    console.log(`Passed ${vectors.length} shared Border geometry vectors and selected plus two-member lossless downloads.`);
}

module.exports = { scenarioBorderGeometry };
