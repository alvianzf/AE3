# Knowledge Library (Library Studio)

The admin-facing UI for organizing, browsing, and maintaining the shared
knowledge base, plus the practitioner-facing read side. This file covers the
library *management* UI/UX and organization model; retrieval/consult
mechanics (how a question actually pulls documents during a consult) are
covered in a separate retrieval-and-consult doc — don't duplicate that here.

Everything admin-side lives in one large component,
`web/src/routes/(admin)/admin/library/+page.svelte`, backed by
`app/graph/store.py` (Neo4j) for documents/folders/topics and
`web/src/lib/components/GraphView.svelte` for the concept-graph canvas.

## One dataset, three organization modes

The Library Studio has a segmented "window switcher" (`mainTab`, one of
`'library' | 'tags' | 'graph'`) that is purely a different *view* over the
same document corpus — no data duplication, no separate collection:

- **Folders** (`mainTab === 'library'`) — documents organized by
  `Document.folder_path`, a plain string path (`"Hormones/Menopause"`).
  `store.normalize_folder_path()` is the one place that string gets a
  canonical shape (trimmed, no leading/trailing/double slashes). A folder is
  "real" either because at least one document uses that path, or because an
  explicit `:Folder` node was created ahead of any document landing in it
  (`store.facets()` unions both). Folders nest arbitrarily by `/`.
- **Tags & Categories** (`mainTab === 'tags'`) — the *same* documents,
  organized by `Document.topics: string[]` instead. A slash-separated topic
  (`"medical/cardiology"`) maps to a hierarchical category tree the same way
  a folder path does. Untagged documents get a dedicated `(Untagged)` node
  (`__untagged__`) so nothing becomes unreachable. This mode has its own
  tree sidebar, breadcrumbs ("Categories > medical > cardiology"), and
  Icon/List/Column views, structurally mirroring Folders mode but reading
  `topics` instead of `folder_path`.
- **Graph** (`mainTab === 'graph'`) — the concept graph (below). Unlike the
  other two, this triggers a real network call (`GET /graph/concepts`,
  hitting Neo4j) the first time it's opened, not something already loaded
  with the page.

Both Folders and Tags modes support the same document operations (drag a
document tile onto a folder/category node or breadcrumb to re-file it;
right-click a folder/category node for rename/delete; right-click a document
for "remove from this category"), and both accept OS drag-and-drop of new
files directly onto a folder/category target, which stages the files and —
once ingestion finishes — automatically assigns the destination
folder/category to the newly placed document.

Each mode also offers three render styles — Icon (grid tiles), List (a
sortable table), and Columns (a Finder-style Miller-column browser, one
column per path level, siblings preserved to the left so you can jump
branches without losing your place).

## Concept graph

A force-directed canvas view (`GraphView.svelte`, built on `d3-force` +
`d3-zoom`, not an off-the-shelf graph library) of the Neo4j Entity graph —
concepts and their relationships, not documents/folders (an earlier two-layer
version also showed documents; that layer was dropped as redundant with
Folders/Tags mode sitting one tab over).

- **Node sizing is data-driven.** `calcNodeRadius()` computes radius from
  `dataScore = mentions + degree + documents` (how often the concept is
  mentioned in text, how many graph edges it has, how many distinct
  documents reference it): `radius = 2.4 + min(28, max(0, score-1)^0.55 *
  1.6)`. A node with little backing data stays near the 2.4px floor; a
  heavily-connected, heavily-mentioned concept grows toward the cap. (This
  2.4px default is 60% smaller than an earlier 6.0px baseline — a deliberate
  density change, not the original design.)
- **Spatial separation.** Simulation forces: link distance 240, charge
  -680 with `distanceMax` 1700, collision radius = node radius + 36. Each
  connected component gets its own `targetX`/`targetY` anchor point so
  disconnected sub-graphs settle into their own regions of the canvas
  instead of overlapping — important once the graph has many small
  unconnected clusters.
- **Blooming on selection.** Clicking a node anchors it in place and arranges
  its direct (1-hop) neighbors radially around it in a generous circle
  (`R = max(300, 240 + neighborCount*28)`, neighbors sorted by existing
  angle so the bloom doesn't scramble the layout's prior sense of
  direction), while every non-neighbor node relaxes back toward its
  component's center. Deselecting restores default link distance/strength
  and lets the whole layout re-settle.
- **Minimap / context HUD.** A small canvas (170×115) in the corner renders
  the full graph at a glance with the current viewport outlined, draggable
  to pan the main view, plus a live cluster count. Exists because the
  "spread disconnected components across their own space" behavior above
  means a large graph can get wide — the minimap is how you don't get lost.

`specs/v15/02`, `04`, and `06` cover the history of these refinements; the
behavior above is what's actually in `GraphView.svelte` today and matches
that history (node-size formula, component separation, and the minimap are
all live, not superseded).

## Icon/size density toggle

A 3-tier size control (Large/Medium/Small, default Large, persisted in
`localStorage['admin-library-icon-size']`) scales grid tile art, SVG icon
sizes, label text size, and whether secondary metadata (item-count pills,
footer hints) renders at all — Small hides them to maximize density, Finder-
style. The `.size-{size}` class cascades from the grid view down into List
view's table rows and Column view's panes, so density is consistent across
all three render styles, not just Icon view. Lives alongside the
Icon/List/Columns view-mode toggle in the toolbar, both independent of which
of the three organization modes (`mainTab`) is active.

## Multi-select and bulk actions

Selection works uniformly across folders, tags, and documents within
whichever mode is active:

- **Click** selects one item; **ctrl/cmd-click** toggles additively; a
  **rubber-band marquee** drag (tracked as `marqueeActive` plus start/current
  pointer coordinates) computes a bounding box against rendered DOM tile
  positions and selects everything inside it, recalculated live as the drag
  moves — this is why the size toggle note above matters: marquee selection
  reads actual rendered coordinates, so it stays correct regardless of which
  density tier is active, rather than assuming a fixed tile size.
- Selection state is tracked separately per mode (`selectedFolderPaths`,
  `selectedTagPaths`, plus a document-id selection set) so switching tabs
  doesn't bleed one mode's selection into another's.
- A selection bar surfaces bulk actions on whatever's selected — move/re-tag
  in bulk, make private/public, clear selection — rather than requiring one
  action per item.

## Multi-file upload and OS drag-and-drop

Files can enter the staging queue (see `specs/ingestion.md`'s staged-review
section for what happens after) via:

- The toolbar's upload control, which accepts multiple files at once.
- Dropping files from the OS directly onto: the sidebar root, a specific
  folder/category node in the sidebar or breadcrumb, the open content area
  (lands in whatever folder/category is currently open), or a folder/category
  tile in the grid — each of these resolves to a different destination
  argument passed to the same underlying upload call, so "drop here" always
  means "stage these, and remember where to place them once ingested."
- Drag state is tracked at multiple levels (sidebar, content pane, individual
  drop targets) with enter/leave/over handlers per target so the UI can show
  a halo on exactly the element files are hovering over, including an
  animated dashed overlay for an external OS drag over the sidebar.

This is distinct from *internal* drag-and-drop (dragging an already-ingested
document tile onto a folder/category to re-file it, same `ondrop` plumbing
but checked for `DataTransfer.files` vs. an internal drag payload to tell the
two apart).

## Practitioner-facing side

A practitioner (`GET /api/me/knowledge`, `app/main.py`'s `me_knowledge()`)
sees the same shared library, filtered and annotated differently than the
admin view:

- **Privacy filtering.** `store.catalogue(1)` returns every document
  (grade-unfiltered — see `specs/ingestion.md` on grade never gating
  retrieval), then any `is_private` document the practitioner has no
  explicit grant for (`core_store.get_accessible_document_ids()`) is dropped
  before the practitioner ever sees it exists. An admin sees everything,
  unfiltered; a practitioner's library view is always this filtered subset.
- **Per-source weighting ("Library weights").** Each document gets a
  `weight` field — `vault.get_source_weights(practitioner_id)` if the
  practitioner has set one, otherwise falling back to the document's own
  admin-set `grade`. This is a personal override layered on top of the
  shared grade, exposed in the practitioner portal nav as **Library
  weights** (`/practitioner/knowledge`, Pro-tier only) and set via
  `PUT /api/me/knowledge/{source_id}/weight`. It does not change the
  document for anyone else or touch the shared `grade` field — purely a
  per-practitioner weighting layered on retrieval ranking.
- **Folder/topic scoping.** `GET /api/me/knowledge/scopes` derives the
  folders and topics a practitioner is allowed to scope a consult to from
  their own already-privacy-filtered catalogue (not `store.facets()`, which
  is admin-only and privacy-unfiltered) — so a practitioner is never offered
  a folder or tag whose only contents are someone else's private documents.
  The actual hard-filter mechanics of folder/topic scoping during retrieval
  (`store.in_scope()`) belong in the retrieval doc, not here — this is just
  where the practitioner-visible scope *options* come from.

## Technical Specs

- **Admin side**: one component, `web/src/routes/(admin)/admin/library/
  +page.svelte`, backed by `app/graph/store.py` (Neo4j) for documents/
  folders/topics and `web/src/lib/components/GraphView.svelte`
  (`d3-force`/`d3-zoom`) for the concept-graph canvas.
- **Practitioner side**: `GET /api/me/knowledge` (`app/main.py`'s
  `me_knowledge()`) reads the same Neo4j catalogue, filtered through
  `core_store.get_accessible_document_ids()` (private-document grants)
  before it reaches the response. Per-source weight reads/writes go
  through `app/vault.py`'s `get_source_weights()`/`set_source_weight()`
  — a *per-practitioner* database (each practitioner has their own
  vault DB/schema), not a shared table keyed by practitioner id, which
  is what makes a weight invisible to every other practitioner by
  construction rather than by a query filter.
- Full endpoint shapes (`GET /api/me/knowledge`, `GET /api/me/knowledge/
  scopes`, `PUT /api/me/knowledge/{source_id}/weight`, `GET /api/graph/
  concepts`, and the admin library routes) are in
  [api-specs.md](api-specs.md) — not restated here.

## Functional Requirements

- Folders and Tags are two independent views over the same document
  set — moving a document between folders never affects its topics,
  and vice versa; neither mode duplicates the underlying document.
- A folder or category is only ever created/renamed/deleted through
  the UI's own operations — there's no way for a document's
  `folder_path`/`topics` edit to silently orphan it into an
  unreachable state (an untagged document always surfaces under the
  dedicated `(Untagged)` bucket, never disappears from Tags view).
- A practitioner never sees a folder/tag whose only contents are
  private documents they have no grant for — `GET /api/me/knowledge/
  scopes` derives its options from the practitioner's own
  already-privacy-filtered catalogue, not the admin's unfiltered one.
- Setting a per-source weight changes only that practitioner's own
  retrieval ranking for that source — it never writes to the shared
  `Document.grade` field, and no other practitioner or admin can see
  it was set.
- The concept graph only fetches (`GET /api/graph/concepts`) on first
  open of the Graph tab, not on every Library Studio page load.

## Non-Functional Requirements

- **Privacy is enforced server-side, not just hidden in the UI**: the
  practitioner-facing catalogue filter (`get_accessible_document_ids()`)
  runs in `me_knowledge()` itself — a private document a practitioner
  has no grant for is never present in the API response at all, not
  merely hidden by client-side rendering logic.
- **No cross-practitioner leakage**: per-source weights live in each
  practitioner's own vault database — architecturally isolated, not
  just filtered by a shared-table query that could have a bug.
- **Graph-view scalability**: node sizing/spatial-separation/bloom
  behavior (`calcNodeRadius()`, per-component anchoring, the minimap)
  exists specifically so a large, multi-cluster concept graph stays
  legible rather than becoming an unreadable hairball as the library
  grows — this is a real design response to scale, not cosmetic.
- **Consistent density across render styles**: the Icon/List/Columns
  size toggle cascades via one `.size-{size}` class so switching render
  style never desyncs from the chosen density tier.

## Data Model

**Neo4j** (`app/graph/store.py`) — see `specs/admin-portal.md`'s Data
Model for the full `(:Document)` property list; the properties this
domain specifically organizes by are `folder_path` (plain string path,
`store.normalize_folder_path()` is the one place it gets canonicalized)
and `topics` (`string[]`, slash-separated for hierarchy, e.g.
`"medical/cardiology"`). An explicit `(:Folder {path})` node can exist
ahead of any document using that path (`store.facets()` unions
document-implied and explicit folders into one list).

**Postgres** (`app/vault.py`, per-practitioner database):
- `source_weights`: `source_id TEXT PRIMARY KEY, weight INTEGER NOT
  NULL, updated_at TEXT NOT NULL` — one row per source this specific
  practitioner has overridden; absence of a row means "use the
  document's own `grade`," not zero.

## Uncertain / worth double-checking in final assembly

- I did not find a Postgres/pgvector-backed "library weight" override beyond
  `vault.get_source_weights()` (SQLite/Postgres via `app/vault.py`, same
  per-practitioner vault database the per-client upload path in
  `specs/ingestion.md` uses) — worth confirming this is the only weighting
  mechanism and nothing in `app/retrieval/` applies a second, separate
  override on top of it.
- The Tags/Categories mode (`specs/v15/10`) and the Folders mode share nearly
  all UI chrome by design ("same data, just different organizationing") —
  I described them as structurally mirrored rather than detailing every
  shared helper function, since the component is ~5800 lines and a line-by-
  line account would be noise; flag if the final assembly pass wants more
  granularity on exactly which tree/column-building helpers are shared code
  vs. duplicated per-mode.
