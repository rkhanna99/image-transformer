# Frontend architecture refactor

**Status: complete — 2026-11-21**

The frontend was reorganized around pages, reusable workspace components, tool features, workspace resources, and job management. The refactor preserves the existing UI behavior and API contracts. `frontend/src/App.tsx` is now 596 lines, down from 2,623 in the initial scan, and primarily wires state owners to page components.

## Ownership

Paths are relative to `frontend/src/`.

| Area | Owner | Responsibility |
| --- | --- | --- |
| Application shell | `App.tsx`, `components/AppHeader.tsx`, `components/AppFooter.tsx`, `config/toolCatalog.ts` | Compose the app, keep tool routes and card metadata together, and handle browser history. The header has no Upload control. |
| Pages | `pages/HomePage.tsx`, `pages/WorkspacePage.tsx`, `pages/SavedResultsPage.tsx` | Render the home, editor workspace, and saved-job workspace. Direct saved-result URLs load through the shared job manager. |
| Reusable views | `components/ToolCard.tsx`, `components/workspace/` | Provide shared tool cards, preview canvas, status, output, and sidebar composition. |
| Workspace resources | `workspace/useWorkspaceSources.ts` | Own browser files, object URLs, selection, metadata drafts, address lookup, staged-source registration, and release. |
| Preview coordination | `workspace/usePreviewScheduler.ts`, `features/{metadata,palette,qr}/` | Keep the one-active-remote-preview lane while each feature owns its preview state, cache, validation, and retry behavior. Border preview geometry remains local. |
| Jobs | `jobs/useJobManager.ts` | Own polling, recovery, saved-job loading, output correlation, and artifact state across tool navigation. |
| Tool features | `features/{metadata,border,palette,qr}/` | Own tool settings panels and generation or preview logic. Metadata address resolution is part of workspace source state; QR preview promotion remains in the QR feature. |
| API and shared types | `lib/toolkitApi.ts`, `types/toolkit.ts` | Keep transport calls and active API types at the client boundary. |

## Legacy frontend retirement

The old server-rendered tool pages, their standalone scripts, and the former global stylesheet have been removed after confirming the React routes serve those screens. The multipart palette form remains supported: its validation response uses the self-contained accessible `templates/palette_validation.html`, returns status 400 on invalid input, retains the submitted color count, and can be resubmitted. Successful form submissions still redirect to saved results, and the React palette API is unchanged.

Development reload configuration now watches the remaining active validation template. Verified unused prototype types and unused print-inspector props were removed. The production `static/ui/` build, public favicon, and saved job assets remain active.

## Behavior preserved

- Tool catalog cards keep their routes, drag-and-drop intake, keyboard access, and responsive layout.
- File picker, paste, filmstrip selection/removal, and browser Back/Forward continue to work.
- Metadata, palette, and QR previews keep latest-edit handling, cache reuse, retry behavior, and staged-source expiry recovery under the shared request limit.
- Border slider previews remain local; generation and download behavior remains unchanged.
- Job output order, polling recovery, saved-result deep links, image downloads, and ZIP downloads remain supported.
- The existing header edit that removed Upload remains in place.

## Verification

- `npm run build` — passed. Vite reports the existing large Three.js chunk advisory.
- `tests/qr_code_browser.cjs` — passed the metadata race/expiry, border geometry, metadata typing, palette drag/revisit, QR typing/reference, output reuse, saved results, and narrow-screen scenarios against the production bundle.
- `python -m unittest discover -s tests` using the disposable test environment — 93 tests passed.
- Invalid multipart palette validation returned 400 with the expected message in the Python suite. A valid multipart palette submission returned a redirect to `/results/`.
- Runtime, test, build, and documentation searches found no references to the retired frontend files.
