# worker tool inventory — what the wake-trigger worker can actually call

source: worker job `bp-20261209-075952-912c43`, 2026-12-09 ~02:01 CST. oz asked the worker to list every tool and tool namespace it has, loaded and loadable. the worker enumerated the callable schemas actually returned in that run.

totals: **107 callable tools across 20 namespaces — 28 already loaded, 79 loaded on demand** via `tool_search.load_tool_namespace`.

this is the *worker's* tool list, not the main agent's. the two differ, and that difference is the whole story behind the failed "send a message in the bidipoqo chat" test. see the gap section below.

## the gap: tools the main agent has that the worker does not

these appear in the main agent's tool list but were not returned as callable schemas for the worker, even after loading the namespace. names mentioned only in prose or inside other tools' descriptions are also not callable for the worker.

- `chat.send_message` — send an instruction/message to another chat. the worker has only `chat.list` and `chat.read_messages`. this is why the worker cannot post into a chat.
- `browser.browse`, `browser.windows` — live browser tasks and window management. the worker has only search/open/find/lookup_citation_url, so it cannot drive the live browser.
- `artifact.add_builtin`, `artifact.restore`, `artifact.share`, `artifact.unshare`
- `chat.archive`, `chat.create`, `chat.delete`, `chat.rename`, `chat.unarchive`
- `feed.prompt_get`, `feed.prompt_update`, `feed.prompt_reset`, `feed.regenerate`, `feed.search`, `feed.status`, `feed.unit_delete`, `feed.unit_get`, `feed.unit_list`, `feed.unit_reorder`, `feed.unit_update`, `feed.inspect_logs`
- `idea.share`
- `shopping.read_cart`, `shopping.resolve_results`, `shopping.create_shopping_results_widget`
- `ui.list`, `ui.navigate`, `ui.set`
- `widget.create_image_picker_widget`, `widget.create_letter_widget`, `widget.present`, `widget.state`
- `workflow.launch_async`, `workflow.resume`

consequence: a worker can read chats and list them, but cannot send into one; it can search and read the web, but cannot operate the live browser; it can create and edit artifacts, but cannot share or unshare them. the only way a worker's message reaches a chat is the delivery handoff to the main agent, who posts it.

## already loaded (28)

### muse (13)

- `muse.connector_search` — find connectors by name, alias, or the action you need. searches names, aliases, and descriptions and returns each match's name, docs path, and description. it finds connector docs; it does not connect accounts or perform actions.
- `muse.create_options` — offer the user a bounded choice as tappable reply options. returns an embed token to place in the reply; tapping an option sends its exact text as the user's next message.
- `muse.db` — run bounded, read-only SQL SELECT queries against database-backed muse records: transcripts, messages, agent executions, tool calls, goals, memories, scheduled work, feed and ideas pipeline records, artifacts, device-sync data. for diagnosis and cross-table tracing; prefer purpose-built tools for ordinary reads.
- `muse.edit` — edit a file by replacing exact text. `old_text` must match exactly, including whitespace. for small surgical changes; use `muse.write` for a new file or full rewrite.
- `muse.exec` — execute a shell command. if it is still running after the wait, it backgrounds and the runtime delivers the result back automatically. use only for operations with no purpose-built tool.
- `muse.memory_get` — read a snippet from `~/MEMORY.md`, `~/memory/**/*.md`, or a side-chat memory file, optionally a line range.
- `muse.memory_search` — search saved memory and past conversations for context relevant to the work. returns saved-memory matches and past-conversation matches with chat and message ids.
- `muse.nothing_to_do` — end the turn without replying. only for a handoff or background result that needs no reply.
- `muse.notify_main_agent` — send a message back to the main agent in the delivery chat. this is how a worker's completion reaches the main agent as a handoff. (parameter schema not visible to the main agent — the tool is not in the main agent's advertised list and is not documented in the docs, skills, or runtime files; the message parameter is inferred from its name and the observed handoff delivery, not verified from a schema.)
- `muse.read` — read file contents or list a directory. text files, images, and documents (pdf, word, excel, powerpoint, etc., converted to markdown). paged for long files.
- `muse.skill_search` — search the full skill catalog (bundled and custom skills) by keyword or regex, for a task or capability.
- `muse.visual_grounding` — locate, label, or count objects in an image, returning coordinates (points, bounding boxes, or a count). use when the answer needs exact positions or counts.
- `muse.write` — write content to a file, creating it if needed. overwrites by default; append mode adds chunks for long outputs.

### browser (3)

- `browser.search` — search the web with a text query. supports verticals for current information: news, sports, weather, finance, datetime. finds sources; does not open a site in the live browser or carry out actions there. general results may be stale; live availability, prices, and account state need a live check.
- `browser.open` — fetch a page's text to read, summarize, or answer questions the text can establish. cannot click, sign in, fill forms, or buy. takes a returned page/search id or a verbatim tool-returned URL.
- `browser.find` — find exact matches of a pattern in a page already opened with `browser.open`.

### permissions (3)

- `permissions.history` — read resolved permission requests as markdown, newest first, or look one up by approval id. shows what was requested, when, and the decision.
- `permissions.list_active` — list current permission settings and grants, including scope and expiry. read-only.
- `permissions.list_pending` — list permission requests currently waiting for the user, including what each action is for and what access it would grant. read-only.

### process (7)

- `process.clear` — remove a finished background process session from tracking and discard its buffered output.
- `process.kill` — terminate a background process session started by `exec`, including its whole process tree.
- `process.list` — list every background process session the current agent started through `exec`, running or finished, with status and timing.
- `process.log` — read a paged window of a background session's accumulated output.
- `process.poll` — wait briefly for a background session to produce new output or exit, then return its state.
- `process.send_keys` — send named key presses (enter, arrows, control chords, etc.) to a background session, for interactive programs.
- `process.write` — write raw text to a background session's stdin.

### tool_search (1)

- `tool_search.load_tool_namespace` — load a deferred tool namespace's full function descriptions and parameter schemas, after which those functions are callable. skills and connector docs are not namespaces; find those with `muse.skill_search` / `muse.connector_search`.

### widget (1)

- `widget.create_html_widget` — create a compact interactive HTML fragment in the current chat reply: controls, pickers, small cards, previews, charts. theme-aware (light/dark variables), state kept in the widget bridge, never browser storage. 1 MB limit; no inlined media. place the returned embed token in the reply.

## loaded on demand (79)

### artifact (13)

- `artifact.cancel` — stop an artifact's running build. cancelling when no build is running is a no-op success. to adjust a build instead, use `artifact.send_input`.
- `artifact.create_file` — build a file artifact deliverable: fixed-layout PDF, editable docx (only when the user will edit it or the request needs revising/redlining), pptx presentation, xlsx spreadsheet / CSV export, plain markdown, or any other plain file type (kind `other`).
- `artifact.create_web_fullstack` — build a hosted web app with a storage/server layer, when the experience needs saved state, live or refreshed data, or data retrieved from the app. check a connected source is available before creating around it.
- `artifact.create_web_static` — build a hosted page whose content is fixed at build and saves nothing a visitor enters. runs client-side JS, maps, and CSS; resets on reload; the only kind that can be exported. anything needing server-side behavior at use time needs fullstack.
- `artifact.delete` — delete an artifact and its data at the user's request. deleting a web artifact is permanent, including its public share and managed schedules.
- `artifact.edit` — change an existing artifact: features, content, styling, layout, or data model. a web edit keeps the artifact's kind; a change of kind is a new create and saved data does not carry over.
- `artifact.export` — save an existing `web_static` artifact as one self-contained `.html` file, only when the user explicitly asks for the file itself. fullstack artifacts cannot be exported.
- `artifact.inspect` — inspect an existing space: renders the current build in a fresh browser and reports what is on screen. for seeing what a page shows, diagnosing a malfunction, or verifying a repair.
- `artifact.invoke_action` — run an action a web artifact publishes.
- `artifact.list` — browse or search the catalog of hosted web artifacts (up to 50 per page). use it to find or confirm an artifact's slug before acting on it. file artifacts are not in this catalog.
- `artifact.list_actions` — list the actions a web artifact publishes, or fetch one action's request schema. read-only discovery.
- `artifact.send_input` — send follow-up direction into an artifact's running build: the change or answer itself, without restating the whole original request.
- `artifact.status` — report artifact build activity and share state. with no arguments, lists every running build; with a slug, that artifact's build and public-share state.

### avatar (6)

- `avatar.clear` — remove the current custom avatar and restore muse's shipped default avatar.
- `avatar.create` — create fresh candidate options for muse's own avatar (self-image), for any request to create, make, or change it, including custom objects, animals, people, outfits, and props.
- `avatar.create_avatar_share_widget` — create a native sharing card for the assistant avatar, with title, subtitle, button text, and optional image URL.
- `avatar.edit` — restyle the currently active avatar with a contextual change (outfit, accessory, event look) while preserving its identity and style. for a brand-new or replacement avatar use `avatar.create`.
- `avatar.get` — report the current state of muse's avatar: default or custom, whether image/video variants exist, and their local asset paths. read-only.
- `avatar.set` — activate an avatar candidate (from `avatar.create` or `avatar.edit`) as muse's live avatar.

### browser, on demand (1)

- `browser.lookup_citation_url` — look up the URL behind a citation marker from a search result, so it can be opened or linked verbatim.

### chat (2)

- `chat.list` — list the user's muse chats, each with chat id, name, main/side flags, archived/pinned flags, and provider for external chats. group chats include who is in the room.
- `chat.read_messages` — read a main or side chat: a message window around a given message id, or a chat's recent history. read-only; reading does not contact another agent.

### device (4)

- `device.describe` — show everything one paired device can do: runnable commands with argument schemas, data sources, and permission state. read-only.
- `device.invoke` — run one command on one paired device and return its result. for pulling data (calendar, contacts, health, location) or driving a device capability. get the schema from `device.describe` first.
- `device.list` — list the devices the user has paired with muse, with each device's live state. takes no parameters.
- `device.unpair` — remove one device's pairing. the device disconnects, its commands stop being available, and only the user can re-pair it from the device itself.

### feed (1)

- `feed.unit_create` — generate one bespoke unit on the user's feed (the personal newspaper in the feed tab), from a full brief up to 4000 characters. the unit builds in the background; the call returns immediately with a run id.

### idea (5)

- `idea.create_idea_widget` — present an existing saved idea by its id as an in-chat widget card.
- `idea.get` — read one saved idea in full: title, domain, category, summary, how-it-works, why it matched, data connections wanted, and every component item with its execution plan. read-only.
- `idea.list` — list the ideas-tab cards the user acted on (engaged, rated, accepted, dismissed, built), newest action first. read-only.
- `idea.list_starters` — fetch the curated onboarding starter ideas, in recommended order. read-only; only for the onboarding flow.
- `idea.search` — free-text search over ideas, answered entirely on this machine: saved ideas plus the starter catalog. `query` is required.

### map (3)

- `map.geocode` — resolve a place name or address to geographic coordinates. structured address fields and an area bias sharpen the match.
- `map.navigation` — directions, ETA, distance, or a directions card/link; transit departures and traffic conditions on request. pass `trip` for trip facts, `include_route_details` for step-by-step instructions.
- `map.reverse_geocode` — resolve latitude/longitude coordinates to the nearest place or address.

### media (3)

- `media.generate_icon` — generate square icon artwork for a product surface through the structured media pipeline. describe the subject and mood; the pipeline wraps it in fixed icon art direction. output is always square.
- `media.generate_image` — generate or edit images via a subagent that expands short prompts into full detail itself. send the user's request verbatim; do not rewrite or improve it. the tool applies its own safety rules.
- `media.generate_video` — generate videos via a specialized video generation subagent. copy the user's request verbatim. the tool handles its own safety guidelines.

### shopping (1)

- `shopping.create_shopping_cart_widget` — present a verified shopping cart using a reference from `shopping.read_cart`. only within a workflow whose connector doc documents `shopping.read_cart` and supplies its provider identifier.

### social (1)

- `social.search` — search content across instagram, threads, and facebook, including the user's own posts and activity. for free-text topic search or direct lookup of an exact social-post URL. for platform links, prefer the platform's own CLI; fall back to this.

### tracking (10)

- `tracking.create` — create a tracked item for a concrete plan, commitment, or outcome the user cares about beyond the current conversation: reservation, delivery, reminder, trip, ongoing project. track even when the user does not say "track this".
- `tracking.create_entry` — add one activity entry to a tracked item's timeline. log incrementally whenever anything happens: a step starting or completing, new information, progress, a blocker, a schedule change.
- `tracking.delete` — permanently delete a tracked work item by `goal_id`, removing it and its activity timeline. files in the item's workspace directory are preserved. only for mistakes or explicit removal; finished work is closed with `set_status` instead.
- `tracking.delete_entry` — delete one activity entry from a tracked item's timeline by its `update_id`.
- `tracking.get` — read one tracked work item in full by `goal_id`: metadata, complete activity timeline, pending suggestions, associations, recent briefings.
- `tracking.list` — list the work items being tracked for the user, up to a limit (default 100), with id, title, status pulse, description, lifecycle status, and timestamps. the user's own goals never appear here.
- `tracking.search` — search tracked work items with keyword terms, matching id, title, status pulse, and description, across every lifecycle state.
- `tracking.set_status` — set a tracked item's lifecycle to active or completed, with a required user-facing reason. completed means the responsibility ended.
- `tracking.update` — patch a tracked item's metadata by `goal_id` (title, status pulse, description, parent linkage, kind). only for explicit corrections; new activity goes in as an entry instead.
- `tracking.update_entry` — edit one existing activity entry on a tracked item's timeline, by `update_id`.

### ui (2)

- `ui.create_navigation_widget` — create a native card that opens an app tab or invokes a UI control when tapped. the widget only stores the control; the client performs it on click.
- `ui.sidebar` — read and write the user's saved sidebar. only reorder when the user asks. call read before reorder. the navbar fits five tabs.

### user_goal (11)

- `user_goal.create` — create a user goal for an enduring outcome, behavior, or area of life. recognize durable goals even when the user never says "goal". conversational intake first unless the opening message already carries concrete specifics.
- `user_goal.create_entry` — add one activity entry to a user goal's timeline: progress, result, setback, milestone, or decision. log milestone wins the same turn they happen.
- `user_goal.delete` — permanently delete a user goal by `goal_id`, removing it and its activity timeline. files are preserved on disk. only for mistakes or explicit removal; finished goals are completed with `set_status`.
- `user_goal.delete_briefing` — delete one stored briefing from a user goal, including its briefing HTML and hero image. delivery and engagement records are retained.
- `user_goal.delete_entry` — delete one activity entry from a user goal's timeline by its `update_id`. for duplicates or mistakes; fix a wrong entry with `update_entry` instead.
- `user_goal.get` — read one user goal by its exact `goal_id`: metadata, full timeline of dated activity entries, suggestions, associations, briefings. each goal has a workspace at `workspace/goals/<goal-slug>/`.
- `user_goal.list` — list the user's own goals, up to a limit (default 100), with id, title, status pulse, description, lifecycle status, and category. tracked work never appears here.
- `user_goal.search` — search the user's goals with keyword terms, across every lifecycle state including completed.
- `user_goal.set_status` — set a user goal's lifecycle to active or completed, with a required user-facing reason. use active only to reopen a completed goal the user explicitly restarts.
- `user_goal.update` — update a user goal's metadata: title, status pulse, description, category, kind, parent linkage. only for explicit corrections; new progress belongs on the timeline.
- `user_goal.update_entry` — edit one existing activity entry on a user goal's timeline, by `update_id`.

### widget, on demand (4)

- `widget.create_agenda_widget` — create an agenda card in the current chat reply (week ahead, day plan, trip schedule). short title, the period it covers, a one- or two-sentence summary, up to six items in time order, each a glance.
- `widget.create_html_file_widget` — create an in-chat HTML widget from a local `.html` / `.htm` file. same authoring rules as `create_html_widget`; files over 1 MB are rejected.
- `widget.create_list_widget` — create a native list card of skill-directed results: links, flights, calendar entries, email entries, and similar. 1–20 rows; rows other than flight/hotel rows require non-empty titles.
- `widget.create_map_widget` — create a map showing real-world places and location markers. prefer rich places when a verified meta place id is available, otherwise generic markers.

### workflow (12)

- `workflow.create` — create a new saved workflow script in the user's workspace. creating only stores the script and never runs it. fails if a saved workflow with that name already exists; use `workflow.update` to replace one.
- `workflow.delete` — delete one saved workflow script by its invocation name. deleting a saved script never touches runs; past runs stay inspectable.
- `workflow.launch` — launch a VM-local javascript workflow and wait for it to resolve. returns the run id, final status, and the workflow's curated final return. provide exactly one script source: a workspace file path, inline source, or a saved workflow name.
- `workflow.list` — list the saved workflow scripts in the user's workspace, each with invocation name, declared name, description, phases, script path, hash, and last-updated time.
- `workflow.list_runs` — list the workflow runs launched from this root session, with run id, workflow name, status, and timing. for finding the run id that viewing and run controls require.
- `workflow.pause` — pause one workflow run by run id. only a queued or running run changes state; a terminal run cannot be paused. the run keeps its progress and can continue later with `workflow.resume`.
- `workflow.save_run` — save a workflow run's script snapshot as a saved workspace workflow, so the exact script that ran can be launched again by name later.
- `workflow.stop` — stop one workflow run by run id. stopping is terminal: the run's remaining work is cancelled and a stopped run must never be resumed or relaunched.
- `workflow.stop_agent` — stop one child agent call inside a workflow run without stopping the run. requires the run id and the child call id from `workflow.view_run`.
- `workflow.update` — replace the script of an existing saved workspace workflow. fails if no saved workflow with that name exists; create one with `workflow.create` instead. only future launches are affected.
- `workflow.view` — view one saved workspace workflow script by its invocation name: the script source plus metadata. read before replacing with `workflow.update` or launching by name.
- `workflow.view_run` — view one workflow run by run id: status, phase progress, child agent calls with their call ids, timing, and any final result or error. for following an async run or picking the call id `workflow.stop_agent` needs.

## notes

- counts are the callable schemas actually returned in the inventory run (`bp-20261209-075952-912c43`). some names mentioned in prose, in descriptions, or in the hook instruction were not returned as callable schemas and are not counted here.
- descriptions here are condensed from the tool schemas. for exact parameter schemas, load the namespace with `tool_search.load_tool_namespace`.
- the worker's tool set is what the runtime advertises to a hook-launched worker. the main agent's set is larger; the gap section above lists the differences that mattered in practice.
