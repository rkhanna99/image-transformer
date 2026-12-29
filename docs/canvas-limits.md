# Canvas allocation limits

Metadata and Border check each actual integer frame before asking Pillow to
allocate or expand it. The check covers source-sized frames, Original headers
and strips, Card and Film frames, Overlay work surfaces, ratio padding, print
padding, Border's uniform and aspect-ratio expansions, and preview destinations.
The ratio and print planners retain their existing rounding rules.

## Configuration

The defaults are a 16,384 pixel maximum edge and 100,000,000 pixels per canvas.
Set these environment variables to positive integers to adjust the limits.

```sh
TOOLKIT_MAX_CANVAS_EDGE=16384
TOOLKIT_MAX_CANVAS_PIXELS=100000000
```

The values are read when processing checks a frame. A malformed or non-positive
value fails closed. The safe job message asks the user to reduce image size or
choose a less extreme ratio. Unexpected exceptions continue to use the generic
redacted job message.

The area limit applies to each Pillow surface. For memory planning, count every
full-size surface that may coexist and every active image job. Use these
lower-bound estimates.

```text
canvas bytes ≈ width × height × 4 bytes per pixel
working bytes ≈ active image jobs × live full-size surfaces × canvas bytes
```

Budget four bytes per pixel for in-memory Pillow RGB and RGBA surfaces, before
decoder, palette, NumPy, allocator and interpreter overhead. Card and Film can
hold the decoded photo, a converted photo and the output frame together. Border
creates each expansion after checking its target. The local Original palette builder
also has a NumPy copy while it fills its strip. Use at least the largest live
surface count for the selected style when choosing the per-job area budget.

The current production launcher uses one Gunicorn worker, but the in-process
job queue has a separate thread count. `TOOLKIT_JOB_WORKERS` sets that count.
When unset, the queue chooses `max(2, cpu_count // 2)`. Include that many
simultaneous image working sets when checking the container memory budget.
Multiple application workers or replicas multiply that count and are outside
the current single-owner store model.

At the default 100 MP area, one surface is about 400 MB. Three simultaneous
full-size surfaces in one job can therefore approach 1.2 GB before overhead.
The existing synthetic large-camera Card compatibility fixture is about 56.4 MP
and remains below the default area and edge bounds. Deployments that need that
workload should reserve room for its source and output surfaces for each
concurrent job. Lower either configured limit or the job thread count when the
available memory is smaller.

## Preview and preset behavior

Full-resolution exports retain their native geometry and are rejected before
any prohibited output or intermediate surface is allocated. A bounded preview
checks the native render frames and the rounded resize and destination sizes it
actually creates. It does not allocate the hypothetical full-resolution ratio
canvas merely to downscale it. Existing preset dimensions, themes, text and
export formats remain unchanged for canvases within the configured limits.
