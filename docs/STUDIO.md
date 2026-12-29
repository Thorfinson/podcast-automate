---
title: Studio
doc_type: frontend
status: current
last_reviewed: 2026-12-25
covers:
  - src/podcast_automate/studio.py
  - src/podcast_automate/studio_worker.py
  - src/podcast_automate/studio_settings.py
  - src/podcast_automate/studio_progress.py
  - src/podcast_automate/studio_messages.py
  - src/podcast_automate/studio_allowances.py
  - src/podcast_automate/studio_scripts.py
  - src/podcast_automate/studio_trash.py
  - src/podcast_automate/studio_text.py
  - src/podcast_automate/status_summary.py
  - src/podcast_automate/production_report.py
  - src/podcast_automate/model_trace.py
  - src/podcast_automate/execution.py
  - src/podcast_automate/attachments.py
  - src/podcast_automate/provided_works.py
  - src/podcast_automate/web/app.js
  - src/podcast_automate/web/index.html
---

# Studio

The Studio is the local browser interface of podcast-automate. It guides one project from the brief through research,
table of contents, script work and reading to the recording, and shows what each job is doing and why it stopped. Its
rules live in [Business logic](BUSINESS_LOGIC.md) and the stage docs [Research](RESEARCH.md), [Scripts](SCRIPTS.md),
[Teaching](TEACHING.md) and [Audio](AUDIO.md). The Studio speaks German or English
([Interface language](#interface-language)); this doc quotes its English labels, with the German ones in brackets on first use.

## Starting the Studio

In the repository, double-click **`Podcast-Studio.cmd`** on Windows or **`Podcast-Studio.command`** on macOS; on Linux
run `sh Podcast-Studio.sh`. This starts the local server and opens `http://127.0.0.1:8765`; keep the server window open
while you work. It uses the installed controller environment `.venv` and finds FFmpeg under `tools/ffmpeg/bin` or on the
`PATH`. After a fresh checkout, first complete [Install on Windows 11](OPERATIONS.md#install-on-windows-11) or
[Install on macOS and Linux](OPERATIONS.md#install-on-macos-and-linux).

Or start it with one command:

```powershell
.\.venv\Scripts\pla.exe studio
```

`--port 8766` chooses another port, `--no-browser` keeps the browser closed. A second double-click opens the running
Studio. **Quit Studio** („Studio beenden“) at the bottom left stops the local server and pauses its active jobs,
which stay resumable at the next start; from the click on nothing new starts, neither by you nor by the scheduler
(`studio_stopping`), and if a job cannot be stopped, the Studio says so and stays open. By default only this computer
can reach the server (see [Studio access](SECURITY.md#studio-access)).

One port serves one Studio. If the port belongs to the Studio of another folder or to another program, the start ends
with `port_in_use`, which names that folder and the `--port` to use instead. Until 2026-12-23 a second Studio on
Windows took the same port beside the first, and its browser window showed and changed the first one's projects.

If the Studio started by double-click on Windows does not find Codex, see
[Check the subscriptions](OPERATIONS.md#check-the-subscriptions). Once that is fixed, **Resume** („Fortsetzen“)
continues the saved job; a table-of-contents draft still waits for your review before the scripts are written.

## Look and layout

The Studio's look is called Sendestudio (why: D-186):
- a dark console on the left;
- yellow for the one thing to do on a page;
- IBM Plex Sans for text and IBM Plex Mono for numbers and times. The Studio serves both fonts itself (`/fonts/`),
  because the page takes nothing from other servers.

**Appearance** („Darstellung“) at the foot of the sidebar, and on the settings page under "Sprache / Language",
switches between three choices:
- **Like the device** („Wie das Gerät“), the default;
- **Light** („Hell“);
- **Dark** („Dunkel“).

The choice is kept per device in a cookie, never in the browser's storage.

A project has three places (why: D-185):
- **Series** („Serie“): the outline and the production;
- **Episodes** („Folgen“): reading and recording;
- **Basics** („Grundlagen“): the brief and the research.

Each place opens on the page where its work waits. Its pages stand as tabs below the title, each with its state. The
running or stopped job stands in one strip at the top of the page, and only while there is one.

Five state badges mean the same everywhere:
- läuft (cyan);
- wartet auf dich (orange);
- angehalten or braucht Hilfe (rose);
- erledigt (green);
- geplant or bereit (grey).

A button that cannot be used now is dashed.

An ElevenLabs voice is named by the account's list. Until the list is loaded the page says "ElevenLabs voice" („ElevenLabs-Stimme“), never
the voice's id.

A workspace without a project leads with **What you need for your first podcast** („Was du für den ersten Podcast brauchst“): what writes, what assembles
the recording and what speaks, with links to the speech service and the keys. **Check what is already there** („Prüfen, was schon da ist“) runs the
[connection check](#choosing-the-text-model) without a project and shows its result in the panel. The page of the
first new project shows the same panel beside the chat. On a server without the check (`workspace_check` in the
capabilities) the button is missing.

**Series** shows an approved outline as one row per episode. A row holds:
- the episode's number, title and chapters (folded);
- its way in four marks: Plan, Text, Prüfung, Ton;
- its next step: "Read" („Lesen“), "Listen" („Anhören“), "writing" („schreibt“) or "next" („als Nächste“).

"Write the next episode" („Nächste Folge schreiben“) and "All … remaining, one after another" („Alle … restlichen nacheinander“) stand in the page head. Once every episode is written,
the series review stands above the rows. An outline that waits for approval is shown in full, as before.

**Episodes** is one page per episode. Its head names the episode's place in the series ("Episode 7 of 20" („Folge 7 von 20“)) and its
title. It has four tabs:
- **Read**: the script. "On to the audio approval →" („Weiter zur Audio-Freigabe →“) is the head's action.
- **Review notes** („Prüfhinweise“): the review's notes, with their number on the tab.
- **Listen** („Hören“): the approval, the recordings and the listening check.
- **Companion material** („Begleitmaterial“): the episode's and the podcast's companion kit.

Both pickers number episodes by the outline („7.“) and choose the same episode.

Explanations that stood open under a control are folded under **How it works** („Wie das funktioniert“):
- what the speech provider does;
- what a revision does;
- what the production steps include.

A production step shows its description only while it runs or stopped. A stopped project's card shows the first
sentence of the stop message; the whole message stands on the project's page.

## Using it from a phone

On Windows, **`Podcast-Studio-WLAN.cmd`** (or `pla studio --lan`) makes the Studio reachable from your home network,
for example from a phone on the Wi-Fi. The server window and the bottom left of the Studio show the address, for
example `http://192.168.178.75:8765`; open it in the phone's browser. Who can connect and what the Studio checks:
[Studio access](SECURITY.md#studio-access).

On the first start, Windows Firewall asks whether Python may be reachable on the network; allow only private networks.
If the Studio already runs for this computer only, the Wi-Fi launch file does not open it again but asks you to close it
first with "Quit Studio" once no job is running, because a running job would be paused.

On a phone the layout changes (why: D-185):
- The places and the settings become a tab bar at the foot of the screen.
- The page head is one line.
- The job strip shows its state in full, on at most two lines, with its buttons below.
- On the reading page the decision ("Your feedback" („Deine Rückmeldung“)) stands above the script.

## Interface language

The Studio shows its pages and its own messages in German or English, the same for every project of the workspace
(why: D-152). The choice is automatic, following the browser's language, or fixed to German or English; a workspace
with a project from before the choice existed (2026-10-07) stays German until you change it. Where the choice is stored and how
„automatic“ decides: [Interface language](CONFIGURATION.md#interface-language); which texts follow it:
[Languages](ARCHITECTURE.md#languages).

- **What follows it.** The pages and the server's own messages; the editorial chat, which answers in the language of
  your latest message and otherwise in the interface language; and the [status briefs](#status-briefs). A job keeps
  the language it started in: its brief and the messages its worker writes stay in it, an automatic resume takes the
  stopped job's language, and a queued recording the language it was approved in.
- **What does not.** The pipeline's own messages, such as a stop reason a run writes, are German and never translated
  ([Stop reasons](#stop-reasons)). Everything a podcast's listeners get, downloads included, follows the project's
  content language ([Downloads](#downloads), [Exports and listening sheet](AUDIO.md#exports-and-listening-sheet)), and
  the command line is English ([Commands](PRODUCT.md#commands)).
- **For the page.** `GET /locale.js` delivers the catalog of the active language over the English one, and
  `/api/bootstrap` names the setting and the resolved language (`ui_language`). `POST /api/ui-language` with
  `{"ui_language": "auto" | "de" | "en"}` saves the choice and answers with it and the resolved language; it is not a
  save of the settings page, and any other value is refused with `invalid_request`. Error answers and a job's stop
  name the language of their message (`message_language`).

## The guided flow

A project runs through six steps. The navigation groups their pages into the three places of
[Look and layout](#look-and-layout); each place shows its pages as tabs:

1. **Brief** („Auftrag“): a single editorial partner asks in the chat for what it needs and proposes
   a brief. It asks early what the series is for (**Series goal** („Ziel der Serie“): "Understand" („Verstehen“), "Evaluate" („Bewerten“),
   "Apply" („Anwenden“), each weighted 0–3) and, for fast-moving fields such as AI practice, how
   current the sources must be (**Source recency** („Aktualität der Quellen“): the last N months); both appear in the
   summary. It treats attachments and posts as pointers to names, works and tools, not as claims the episodes must
   check. You state topic, prior knowledge, depth and language in your own words; text model, audio provider, voices
   and execution are set on the [Settings page](#settings-page), not in the chat. **Apply this selection** („Diese Auswahl übernehmen“) saves the reviewed summary. The chat grants no plan or audio approval. Stored voice samples
   stay reachable through the collapsible voice library. Credentials belong only in the key field of the settings page.
   The partner's replies are shown with their formatting (bold labels, lists); your own messages stay plain text. Once
   a project has research or later work, the page leads with the saved brief (a waiting proposal with its
   "Apply this selection") and folds the conversation under **„Gespräch mit der Redaktion“** (conversation with the
   editorial team); it opens by itself while a message waits for an answer (why: D-161). The input box stays pinned at
   the foot of the conversation only while its attachment panel is closed, and never on a phone.
2. **Research** („Recherche“): searching, downloading and evaluating sources and checking the dossier run automatically
   after the start; the result is readable here. Then the table of contents is drafted; an existing plan can be opened
   directly. A new research is marked as a restart of its own. The dossier is shown by its structure: an overview,
   **Guiding questions and coverage** („Leitfragen und Abdeckung“) with each question's state and number of findings,
   short lists such as the open questions, then **Findings by guiding question** („Befunde nach Leitfrage“), each
   question folded with its findings titled by their first sentence and kind, and long lists such as the sources folded
   at the end. Finding ids, source-section ids, claim-type values and the run id are left out (the run id stands under
   "Technical details" („Technische Angaben“)); the dossier file itself is unchanged (why: D-162). A dossier without finding headings is shown
   as one document.
3. **Table of contents** („Inhaltsverzeichnis“): review episodes, chapters, guiding questions and explanation steps and
   have them revised if needed. **Approve & write the first episode** („Freigeben & erste Folge schreiben“) approves
   exactly this plan state and writes its first episode; the page then writes the others in order
   ([Writing the episodes](#writing-the-episodes)). A
   table of contents appears only when its draft is finished: while a new draft or a revision runs, the previous plan is
   hidden, and a stopped draft shows only its hold card (why: D-100). Only a finished draft can be revised or approved;
   after a stopped draft, continue with **Draft a new table of contents** („Neues Inhaltsverzeichnis entwerfen“).
4. **Drafting** („Ausarbeitung“): each episode's teaching stage (story material, story research, orientation
   sheet), the story agent's session, the quality review and publishing are automatic phases of one job, with no
   extra click between them. The page shows the current episode, finished results and concrete open points.
   Supplementary research and internal corrections belong here.
5. **Read scripts** („Skripte lesen“): each episode becomes readable once its complete draft is saved. Its review state
   reads "Draft" („Entwurf“) (the story agent's checked draft) or "Reviews passed" („Prüfungen bestanden“), after
   publishing "Ready for review" („Fertig zur Durchsicht“). Further episodes appear in the selection automatically. An
   opened version stays in place while you read; when a newer text or review state exists, **Load the current version** („Aktuellen Stand laden“) loads it. Previews get no audio approval. After the script work, the published versions can be
   commented on and then explicitly approved for audio. The reader bar holds **‹ Previous** („‹ Vorherige“) and **Next ›** („Nächste ›“)
   around the episode picker, which names each episode in full and shows a state only for previews. **Mark as read** („Als gelesen markieren“) marks the published script state; a revised episode reads as unread again. The marks are
   kept in the project (`studio/reader_state.json`), so they follow you to the phone (why: D-163). The margin starts
   with **On to the audio approval →** and the feedback field. Speakers carry their host names, or without names the
   voice each host speaks with in this episode, such as „Erinome · Host A“.
6. **Recording** („Vertonung“): the checkbox confirms the script state you read, with the provider and voices shown,
   and **Generate audio** („Audio erzeugen“) starts the recording. Finished takes are listed under **Listen to all finished episodes** („Alle fertigen Folgen anhören“), which **Listen to the podcast** („Podcast anhören“) on the
   overview leads to. The page, including the size estimate for Gemini: [Recording flow](AUDIO.md#recording-flow).
   A recording made for an earlier state stays playable and says what changed since ("changed: speaking pace" („geändert: Sprechtempo“), from the
   server's `audio_stale`: script, voices, provider, model, pauses, pace, styles, alternate roles, music); the page
   names it once above the approval (why: D-160). The voices compared are the ones the recording spoke, with the
   third host's in a project that has one (`for_hosts`); until 2026-11-08 every three-host recording read "changed: voices" („geändert: Stimmen“). A podcast with music shows it on the approval card under "Music" („Musik“)
   ([Music](AUDIO.md#music)). A recording whose MP3 lacks the AI marking reads "changed: AI marking"
   („geändert: KI-Kennzeichnung“) and is offered with the music-only ones in **Assemble {n} episodes again with music**,
   from the cache (D-231). A three-host project on the workspace's ElevenLabs choice without a third voice opens
   again; none of its recordings counts as current until a third voice is set.

A spoken form set for a sentence that a revision has changed since is not spoken. The reading page marks it
**no longer fits the text, please check** („passt nicht mehr zum Text, bitte prüfen“), shows the earlier sentence and
offers **Keep for the new text** („Für den neuen Text behalten“) and **Remove spoken form** („Sprechform entfernen“);
forms whose passage is gone are listed below the script, and the approval card counts both (`spoken_stale`). Each
recording's line names what it asked of the speech service: requests, characters, answers thrown away and, for
ElevenLabs, credits; the line below the list adds them up. A recording from before 2026-12-23 shows nothing, or its
takes' credits where the cache still knows them.

The pronunciation check, the panels for spoken forms, host names and editorial notes, re-rendering one segment and the
listening review are described in [Spoken forms and pronunciation](AUDIO.md#spoken-forms-and-pronunciation),
[Re-rendering one segment](AUDIO.md#re-rendering-one-segment) and
[Exports and listening sheet](AUDIO.md#exports-and-listening-sheet).

Which approval each step needs and what it is bound to: [Human approvals](BUSINESS_LOGIC.md#human-approvals). Older
projects show their existing research, scripts and published audio files; **Draft the table of contents** („Inhaltsverzeichnis entwerfen“) creates a separate plan to review.

**Trial project.** Under the message box of a new project's brief page, the checkbox **Trial: a narrow topic, one short episode** („Probelauf: kleines Thema, eine kurze Folge“) (trial: a narrow topic, one short episode; never preset) creates a trial project, with a short note
on what to expect built from the trial's limits (`/api/bootstrap` → `trial`). With it ticked, an empty message is
allowed: the project then takes the sample topic of its language. The request that creates the project
(`POST /api/projects`) carries `"trial": true` (`trial.trial_brief`), and its research and script runs keep to the
trial's small limits ([Trial project](BUSINESS_LOGIC.md#trial-project); why: D-157). The editorial partner of a trial
steers toward a narrow topic. A "Trial" („Probelauf“) chip marks the project on its overview card and every page head. It then
runs through the same six steps as every project.

Automated tests cover plan approvals, stale text and voice states, assistant proposals without automatic project
changes, resume, the local HTTP access barriers, key handover, audio downloads with seek positions and the UI states
(see [Automated checks and early audio test](QUALITY.md#automated-checks-and-early-audio-test)). Automated content reviews
do not guarantee excellent narration; your reading stays deliberately part of the flow. A full run with a new topic and
a listening test remain the practical acceptance (see V-18).

### Writing the episodes

A series is written in order, one run per episode, each reading the episodes before it (why: D-184; the rule:
[Writing a series in order](SCRIPTS.md#writing-a-series-in-order)). Until 2026-11-01 the approval wrote every episode
in one job, and **„Schreiber“** (writer) in the job summary chose between the story agent and the writing prompt
(`studio/writer.json`); both ended with D-184.

- **On the outline page.** Once the outline is approved, each episode reads **written** („geschrieben“) or
  **next**, and the panel **„Folgen schreiben“** (write the episodes) says how many are written and
  which comes next, with **Write the next episode** (write the next episode, action `episode`) and, while more than
  one is left, **All {n} remaining, one after another** („Alle {n} restlichen nacheinander“) (all n remaining one after the other, action `episodes`). The
  batch publishes one episode after the other and stops where one stops; while one is reviewed, the next is already
  written and the one after it collects its material ([Overlapping episodes](SCRIPTS.md#overlapping-episodes); why:
  D-293). The job shows the run of the episode it finishes next; the job bar names the others after **alongside**
  („nebenher: Folge 6 wird geschrieben“), and in the panel they carry what they do instead of "next"
  (`job.series_ahead`, read from `studio/series_runs.json`). "Stop" („Anhalten“) ends every running
  episode, and finished ones stay. While the batch runs, **Stop after this episode** („Nach dieser Folge anhalten“)
  beside "Stop" lets the episode it writes now finish, published and read for its tags, and then ends the job as done
  instead of starting the next one; the bar then says **Stops after this episode** („Hält nach dieser Folge an“) with
  **Keep writing** („Doch weiterschreiben“) to take it back, and once it ended, which episode comes next. The runs
  ahead begin no further stage from the moment of the wish and stay saved; once the episode is published, the bar says
  **Stops once the running step is done** („Hält an, sobald der laufende Schritt fertig ist“,
  `job.series_stopping`) until the last of them has finished its stage. The wish
  names the series' outline, not the job (`studio/stop_after_episode.json`; why: D-237): a chat, a connection check,
  a voice sample or a run of another lane keeps it, the series' resume carries it, also the scheduler's after a quota
  wait, and a new job of the script lane ends it. Until 14 November 2026 it named the job, so the check behind the
  login stop card removed it and the automatic resume wrote every remaining episode. The button shows only on a
  server that offers it (`stops_after_episode`; why: D-207). **Resume** on the approved outline's own
  run writes its next episode too.
  An episode the batch stopped at is resumed with the rest of the batch: it is finished, then the remaining episodes
  follow (the rule: [Writing a series in order](SCRIPTS.md#writing-a-series-in-order)). These actions need the approved outline (`plan_approval_required`) and refuse once every episode is written
  (`series_written`).
- **The series review.** After the last episode the job runs the series review by itself; otherwise the panel
  **Series review** („Serienprüfung“) offers **Start the series review** („Serienprüfung starten“, action
  `series_review`), refused with `series_incomplete` while an episode is unwritten. When it finds points, the panel
  lists them per episode, each with **Revise with these notes** („Mit diesen Hinweisen überarbeiten“): a revision
  job (`revise`) whose feedback is the points. Once an episode was revised since the review, the panel says so and
  offers **Review the series again** („Serie erneut prüfen“); a stopped review can start again
  ([Over an outline's published episodes](SCRIPTS.md#over-an-outlines-published-episodes)).
- **Revising one episode.** On the reading page, **Have this episode revised** („Diese Folge überarbeiten lassen“)
  sends the feedback field to the story agent, which changes what it asks and keeps the rest; the episode is reviewed
  again and needs a new audio approval ([Revising a script](SCRIPTS.md#revising-a-script)). **New length in minutes** („Neue Länge in Minuten“)
  (10 to 60) gives the revision its own length; empty keeps the planned one, which the field
  shows (`planned_minutes` from the episode's `episode_plan.yaml`). The server refuses other values with
  `invalid_revision` before a worker starts.
- **Revisions wait their turn.** A revision asked for while the project works (a text run, a recording of the
  project, or every place taken), or while other revisions wait, goes into the project's revision queue
  (`studio/revision_queue.json`) instead of being refused; the button then reads **Queue this revision** („Überarbeitung vormerken“), and the series review's **Revise with these notes** queues the same way. The reading page
  lists **Queued** („Vorgemerkt“) with episode, length, the feedback (one line; opened, the whole of it) and **Remove** („Entfernen“, route `revision_queue`, by the
  row's `key`); a newer request for an episode replaces its row at the end. The scheduler (`start_revisions`)
  starts them one at a time, in the order asked, once nothing of the project runs; each reads the episodes before it as
  published by then. A stopped script run of the project (`job.json` or `paused_script.json` in an attention state)
  holds the queue, because a new script job would take its stop card (`revisions_held`, „Wartet: Ein angehaltener Lauf
  …“). The detail names that run (`revisions_held_by`: job, run and stop code), and **Continue without that run** („Ohne diesen Lauf weitermachen“)
  lets the queue go on past one that cannot be resumed, such as after `inputs_changed`: the route `revision_queue` takes `{"release": true, "job_id": …}`
  with the job the page showed (another one is refused with `job_changed`). The stopped run stays on disk; the
  next revision takes its stop card. A run whose worker ended unseen counts as stopped too: the scheduler
  settles every project's job first (`settle_jobs`), so a queued revision cannot take its place with no page open.
  A request that start's own rules refuse keeps its reason in its row, and the next one goes on (D-191); so does one
  whose worker could not be started. The revision that is being written, asked for again with the same feedback and
  length, is refused with `revision_running`, and so are the remaining episodes while they are being written: a double
  click paid for the same work twice.
- **The remaining episodes wait too.** While the project works, or while rows wait, the outline page's batch button
  reads **Queue all {n} remaining** („Alle {n} restlichen vormerken“) and queues one row, **All remaining episodes** („Alle weiteren Folgen“,
  key `episodes`), behind the rows asked before it; the outline page lists the queue as the
  reading page does. It starts as the batch would (`episodes`), from the then current next episode. "Write the next episode" alone does not queue. A request for `episode` or `episodes` may carry `minutes` (10 to 60), which every
  episode it writes is given instead of the outline's length ([Writing a series in
  order](SCRIPTS.md#writing-a-series-in-order)). Beside the writing buttons, **Minutes per new episode** („Minuten je neuer
  Folge“) sets that length for the next episode or every remaining episode; empty keeps each episode's planned
  length. A queued request shows it in the row as „je {n} Minuten“. The detail's `queues_series` tells the page that
  the server queues the batch; a server older than D-192 refuses it while the project works, and the button stays
  closed (D-192).
- **While the agent works.** The progress names its steps ("Drafting the orientation sheet" („Orientierungsblatt wird erstellt“), "The story agent plans and writes the episode" („Der Erzähl-Agent plant und schreibt die Folge“), "An editor reads the story agent's draft" („Ein Lektor liest die Fassung des Erzähl-Agenten“)), and the production view shows the stages
  "Story material" („Erzählmaterial“), "Story agent" („Erzähl-Agent“), "Quality review" („Qualitätsprüfung“) and "Make available for review" („Zur Durchsicht bereitstellen“). The reading preview of an episode reaches "Reviews passed" once
  its review leaves nothing that blocks. The agent needs the Claude subscription's sign-in, or Claude on the Anthropic
  API key as the text model, which bills its sessions ([Calls and access](SCRIPTS.md#calls-and-access)).

## Attachments and provided works

### Attachments

At **New project** („Neues Projekt“) → "Brief" you can attach several **.md**, **.txt** or **.docx** files
below the message box (**Attach files** („Dateien anhängen“)), describe how to use them if needed, and click
**Send** („Senden“). Without accompanying text, the partner proposes a project from the files, takes the wishes they
contain into account and asks for what is missing. You still review the summary before "Apply this selection".

Active attachments are visible after reloading and under "Research". **Remove** takes a file out of the
active inputs; earlier model calls and research snapshots stay traceable. After attachments change, the partner must
update its summary before you can apply it. Uploading the same file again creates no second active copy. Changes are
locked while jobs run.

Limits (`attachments.py`): up to **10 attachments per project** (`MAX_FILES`), text files up to **256 KiB** each
(`MAX_FILE_BYTES`), DOCX up to **2 MiB** (`MAX_DOCX_BYTES`), up to **1 MiB of extracted text** in total
(`MAX_TOTAL_BYTES`), and up to 4 MiB of files per send (`MAX_TRANSFER_BYTES`). TXT and MD must be UTF-8 (with or without
BOM) or UTF-16 with BOM. DOCX is read locally without Word, as main text including tables; images, layout, headers,
footers and footnotes are dropped. Save password-protected files as a normal DOCX or TXT first.

The server stores UTF-8 text copies under `inputs/uploads/` with short, self-generated names, keeps the original names
in the index `inputs/attachments.json` and registers the copies in `local_sources`; the original files stay unchanged.
Which `local_sources` entries the Studio accepts and which files a research run reads:
[Local files](SECURITY.md#local-files).

All attachments flow into the setup context; above 60,000 characters together (`attachments.CONTEXT_CHARS`) the partner
uses explicitly marked excerpts. The research reads the full text copies and, as with other sources, selects the
relevant sections for evaluation. Very short notes suit the brief but may fall below the minimum length of source
extraction. Claims from notes or desired results must be supported by independent sources or treated as open.

"Send" sends the text to the selected text model. An upload alone starts neither web research nor recording.
Credentials do not belong in files; detected keys are rejected ([Secrets and keys](SECURITY.md#secrets-and-keys)).

### Missing works

On the "Research" page, **Missing works** („Fehlende Werke“) lists the books and articles that blocked sub-questions
(or sub-questions in a new attempt after a block) need as the original work and that no free source provided, each
with the questions that need it. Obtain the work through a library, interlibrary loan, subito or purchase and upload it
there as PDF, EPUB without copy protection, saved web page or text file (up to 150 MiB,
`provided_works.MAX_WORK_BYTES`; books up to 2000 pages, `pdf_text.BOOK_PAGES`). Under **Upload another work** („Anderes Werk hochladen“) you enter author, title and year
yourself.

An uploaded work is stored under `inputs/works/` with its reference in `inputs/works.json`, next to the brief, so a
running run stays resumable. Unlike an attachment it counts as **evidence**, not as a note: the research reads it at
the next step as a primary work (provenance: „vom Herausgeber bereitgestellte Kopie“ (copy provided by the editor)) and
retries the questions it was uploaded for; a paused run does so when resumed. Quotes are checked verbatim against the
file as always. Shadow libraries are not an admissible source.

**Refused sources** („Gesperrte Quellen“) below lists the addresses a publisher or a bot check refused (HTTP 401,
402, 403, 451, or a check page or a page without text instead of the document) for which no free copy was found, as long as a blocked
question, or one in a new attempt, met them in its searches (`provided_works.refused_sources`, from the run's
`question_research/state.json`, at most 40). Each shows the title its search gave, the refusal and the questions,
and opens in your own browser in a new tab. Save the document there and upload it in the row's own field: it is
stored with the address (`source` in `inputs/works.json`), its row reads "uploaded" („hochgeladen“), and the research reads it
and retries its questions as above (why: D-199).

## Settings page

The **Settings** („Einstellungen“) page sits at the top next to **Overview** („Übersicht“). Its values apply to all
projects:

| Section | What you set there |
| --- | --- |
| **Text model** („Textmodell“) | One of the presets; see [Choosing the text model](#choosing-the-text-model). Below them a line names the measured money per call of Claude Sonnet 5.5 and Opus 5.5 in research and script work, that a whole series took 1,400 to 1,800 calls in October 2026, and that the last one measured, on 10 November 2026, took 873 ([Money limit](BUSINESS_LOGIC.md#money-limit)). |
| **Web search** („Websuche“) | **Through the text model** („Über das Textmodell“) (through the text model: Claude and Codex search with their own tools, the default) or **Through Perplexity** („Über Perplexity“) (through Perplexity: the Studio searches itself and the text model chooses among the results). Perplexity lets every text model research, an OpenRouter model included, needs the Perplexity key and a money limit, and costs about 0.005 USD per search request. New research and script runs take the choice; running ones keep theirs ([Research runs and their web search](BUSINESS_LOGIC.md#research-runs-and-their-web-search)). Below it, **Contact address for Unpaywall** („Kontaktadresse für Unpaywall“): with an address, the search for a free copy of a blocked source also asks Unpaywall, which receives the address with every request; empty leaves Unpaywall out. Saved with the workspace settings, not in the credential store; each new job's worker reads it (`studio_settings.unpaywall_email`, [Pipeline](RESEARCH.md#pipeline)). |
| **Audio** | Provider (Qwen, Gemini through Google, ElevenLabs, Gemini through OpenRouter), speech model (Gemini, ElevenLabs), the voices of host A and host B (for ElevenLabs the voices of your account, loaded with the ElevenLabs key, your own first, **Reload voices** („Stimmen neu laden“)), **Voice of host C (three speakers only)** („Stimme Host C (nur bei drei Sprechern)“) (the voice of a third host, automatic by default, chosen on ElevenLabs; [Three hosts](AUDIO.md#three-hosts)), the three pauses ([Pause minimums](AUDIO.md#pause-minimums)), **Speaking pace · German** („Sprechtempo Deutsch“) and **Speaking pace · English** („Sprechtempo Englisch“) (speaking tempo per language, [Speaking pace per language](AUDIO.md#speaking-pace-per-language)); for Gemini and ElevenLabs whether expression tags are set before recording. For Google and ElevenLabs also the style of each role with its presets and **Style of host C** („Stil von Host C“), **Speak … unhurried** („… ohne Eile sprechen“) per language, **Swap roles from episode to episode** („Rollen von Folge zu Folge tauschen“) and, for Google, **▶ Conversation sample** („▶ Gesprächsprobe“) of exactly this selection ([Style and roles](AUDIO.md#style-and-roles), [ElevenLabs](AUDIO.md#elevenlabs)). A project may hold a choice of its own instead ([A project's own speech choice](AUDIO.md#a-projects-own-speech-choice)): the recording page's panel **This project's speech provider** („Sprachanbieter dieses Projekts“) sets it, the third host's voice included, and **Back to Settings** („Wieder wie Einstellungen“) removes it. |
| **Execution** („Ausführung“) | See [Sequential or parallel](#sequential-or-parallel). |
| **Without asking** („Ohne Rückfrage“) | See [Pre-approvals](#pre-approvals). |
| **Limits** | Model calls per run, sources and search rounds per research, the time limit of one model call, and **Money limit per run in USD** („Kostengrenze je Lauf in USD“), required for a text model billed to a key and for the web search through Perplexity: saving either without it is refused with `cost_limit_required` ([Money limit](BUSINESS_LOGIC.md#money-limit)). |
| **Claude** | The switch for bought extra usage ([Studio settings](CONFIGURATION.md#studio-settings)). |
| **OpenRouter key** („OpenRouter-Key“) | The key for OpenRouter text, Gemini audio through OpenRouter and Jev: **Store key** („Key hinterlegen“), **Remove key** („Key entfernen“). Every key panel says where its key comes from (the credential store, this session only, or an environment variable of the server), and one note above them names the store; handling in [Keys in the credential store](SECURITY.md#keys-in-the-credential-store). |
| **Google key** („Google-Key“) | The key for Gemini audio through Google and the conversation samples, with the same two buttons; handling in [Google key in the Studio](SECURITY.md#google-key-in-the-studio). |
| **ElevenLabs key** („ElevenLabs-Key“) | The key for recordings through ElevenLabs and the list of your ElevenLabs voices, with the same two buttons; handling in [ElevenLabs key in the Studio](SECURITY.md#elevenlabs-key-in-the-studio). |
| **Anthropic key** („Anthropic-Key“) | The key for Claude on your Anthropic API key (`claude_api`), with the same two buttons; every call is billed to your Anthropic account. Handling in [Anthropic key in the Studio](SECURITY.md#anthropic-key-in-the-studio). |
| **Perplexity key** („Perplexity-Key“) | The key for the web search through Perplexity, with the same two buttons; only the search queries go to Perplexity, and every request is billed to your Perplexity account. Handling in [Perplexity key in the Studio](SECURITY.md#perplexity-key-in-the-studio). |
| **CORE key** („CORE-Key“) | CORE's free key for free copies of blocked sources, with the same two buttons; only the title or DOI of the work goes to CORE. Handling in [CORE key in the Studio](SECURITY.md#core-key-in-the-studio). |

Below the title, links jump to each section, and **Keys** shows whether the OpenRouter, the Google, the ElevenLabs, the
Anthropic, the Perplexity and the CORE key are there ("✓ stored" („✓ hinterlegt“) or "missing" („fehlt“)), entered in the Studio or taken from the server's
environment; the same mark stands on each key's panel. The key itself never reaches the page. The text models are
grouped by how a call is paid: **Through your subscriptions · no API costs** („Über deine Abos · keine API-Kosten“),
**Through your Anthropic API key · paid per call** („Über deinen Anthropic-API-Key · pro Aufruf bezahlt“) and **Through OpenRouter · paid per call** („Über OpenRouter · pro Aufruf bezahlt“); a paid group
names its missing key ("Anthropic key missing" („Anthropic-Key fehlt“)). What each costs folds under **What does each text model cost?** („Was kostet welches Textmodell?“)
(why: D-161).

**Save settings for all projects** („Einstellungen für alle Projekte speichern“) saves the page from a bar pinned at
its foot, which reads **Unsaved changes** („Ungespeicherte Änderungen“) after an edit and **Everything saved** („Alles gespeichert“) otherwise; leaving the page with unsaved edits asks first. On a phone the bar stays above the episode player.
Storing or removing a key acts at once and is no unsaved edit, and reloading the ElevenLabs voices keeps unsaved
edits. On the settings page and the overview, the sidebar lists the projects instead of a project's
places. The chip at the top
reads **Applies to all projects** („Gilt für alle Projekte“) once the workspace settings are saved, **Still per project** („Noch je Projekt“) before. Storage, the values shown before the first save, and when running jobs pick up a
change: [Studio settings](CONFIGURATION.md#studio-settings) (why: D-108). The project page only shows the settings,
with **Open settings** („Einstellungen öffnen“).

## Choosing the text model

Text and audio providers are chosen independently; asked about them, the editorial partner points to "Settings".

The "Text model" section offers the presets of `text_settings.TEXT_PRESETS`;
[Providers and models](PRODUCT.md#providers-and-models) lists them with their models, reasoning levels and the
minimum Claude Code versions. New Studio projects start with **Automatic · Claude, otherwise Codex** („Automatisch · Claude, sonst Codex“). A saved choice that matches no preset stays selectable as "So far: …" („Bisher: …“)
(so far: …). For OpenRouter presets, **At most output tokens per call (OpenRouter only)** („Höchstens Ausgabe-Tokens je Aufruf (nur OpenRouter)“) (at most output tokens
per call, OpenRouter only) caps the answer length. Other model IDs can be given on the command line
([Choosing the provider on the command line](SCRIPTS.md#choosing-the-provider-on-the-command-line)).

With "Automatic" („Automatisch“) the model cannot be set, and the reasoning level only jointly for both subscriptions (`low` to
`xhigh`, `text_settings.SHARED_EFFORTS`; for example "Automatic · Claude, otherwise Codex · high" („Automatisch · Claude, sonst Codex · high“)); to set them
individually, choose a fixed provider. How the automatic choice picks a subscription per call, when it switches and
which provider runs the web research:
[Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection). An older Claude Code stops
a job with a fixed Claude choice with the hold card **Claude Code too old** („Claude Code zu alt“), an older Codex one
with a fixed Codex choice with **Codex too old** („Codex zu alt“).

The choice applies to the editorial chat, table of contents, the teaching stage, the story agent's critiques, the
quality reviews and the [status briefs](#status-briefs). The story agent itself is Opus 5.6 on the Claude
subscription, or on your Anthropic key with a "Claude on the Anthropic API key" („Claude über den Anthropic-API-Key“) preset
([Calls and access](SCRIPTS.md#calls-and-access)). How each provider is called: [Text provider adapters](ARCHITECTURE.md#text-provider-adapters).

**Check connections** („Verbindungen prüfen“) on "Brief" shows both subscription logins and the quota
state; research and planning can start as soon as one subscription or Claude on the API key is usable, while **Writing
scripts (Claude Code)** („Skripte schreiben (Claude Code)“, check `story_writer`) needs Claude, whatever the text model
is, and without it the check reads as not ready (the same checks as
[`pla doctor`](OPERATIONS.md#quota-and-installation-check); here the `claude_api` and `perplexity_search` checks also see
a key entered on the settings page, while `pla doctor` reads only the environment). **Web search through Perplexity** („Websuche über Perplexity“) only says whether the Perplexity key is there and never makes a job unready. What it checks
with Gemini audio:
[Providers and models](PRODUCT.md#providers-and-models).

The same check works without a project (`POST /api/check`, `studio_worker.connection_checks`): it looks at the installed
tools, the logins, the stored keys and the speech provider of the workspace settings, asks no model and writes nothing.

With a text model billed to a key (OpenRouter, Claude on the Anthropic API key), the Studio refuses a billed action
(chat, research on the API key, table of contents, scripts, revision, expression tags, companion kit) with
`cost_limit_required` before any worker starts while no money limit is set; research with OpenRouter text searches on
the subscriptions and needs none ([Money limit](BUSINESS_LOGIC.md#money-limit)). With the web search "Through Perplexity"
the same refusal holds for research, table of contents, scripts and revision on any text model, and research with
OpenRouter text runs on the OpenRouter model instead of the subscriptions.

The job status shows the choice the run saved, even if other settings were saved for new jobs since; below it,
**Current provider** („Aktueller Anbieter“) shows the quota state and reset of both subscriptions from the last model
call. Older jobs without an explicit choice appear as "not set" („nicht festgelegt“) and get no new defaults when resumed.
Where a run stores its choice: [Run folder and manifest](ARCHITECTURE.md#run-folder-and-manifest).

### Continuing with another provider

Every script and research job can continue with another text provider at any time: below the job's saved text choice,
**Continue with …** („Weiter mit …“) offers "Claude, otherwise Astra (xhigh)" („Claude, sonst Astra (xhigh)“), "Astra (xhigh), otherwise Claude" („Astra (xhigh), sonst Claude“), "Claude only" („Nur Claude“), "Astra (xhigh) only" („Nur Astra (xhigh)“), "OpenRouter · paid per call" („OpenRouter · bezahlt pro Aufruf“) with a model selection,
and "Claude on the Anthropic API key · paid per call" („Claude über den Anthropic-API-Key · bezahlt pro Aufruf“) (Claude on the Anthropic API key · paid per call). "Claude only" and the API key show a **Claude model** („Claude-Modell“) list, preselected with the run's own Claude model; a
chosen model works at its preset's level, Sonnet at high (D-170). The hold card's "Resume with Claude" („Mit Claude fortsetzen“) keeps the
catalog default. Both
paid choices show a field **Money limit USD** („Kostengrenze USD“) for this run, which the switch needs unless the
run already has one; **Apply** („Übernehmen“) saves the choice. If a job with a fixed provider stops because its subscription is
exhausted, the hold card offers the other one: **Resume with Astra (xhigh)** („Mit Astra (xhigh) fortsetzen“) for Claude,
**Resume with Claude** for Codex. When the switch applies and what it keeps: [Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection).

## Overview, navigation and hold cards

The overview lists each project once, as a card: those waiting for you first, then running ones, then the rest; it
sorts the cards again on every refresh, so a project that starts waiting moves to the front. A card holds:
- the project's state as one badge (läuft, wartet auf dich, angehalten, braucht Hilfe, erledigt or bereit; its tooltip
  names every step's state);
- the episodes planned, written and recorded, with one mark per planned episode;
- one line of state (for a research or script run a second line with its numbers: „49 von 74 geprüft · 6 in Arbeit ·
6 blockiert, 4 davon nur wegen Vorfragen · Aufrufe 1119 von 1500“, or the segments done; in the overall review the round and the sent-back
sub-questions done again instead, as in „Gesamtprüfung Runde 2 · 10 von 10 nachgebesserten Teilfragen fertig“;
`cardProgress`), and its next
action as the one filled button,
such as "Read scripts" or "Approve plan" („Plan freigeben“); otherwise **Open** („Öffnen“). A stopped project's card carries the
step its page recommends as that button, done in one click on the overview: **Resume** where the header offers
it, **Resume with fresh attempts** („Mit neuen Anläufen fortsetzen“) where the server would accept fresh attempts, **Adopt the recommendations and resume** („Empfehlungen übernehmen und fortsetzen“) or **Raise limits and adopt recommendations** („Limits anheben und Empfehlungen übernehmen“) for the advisor's retry advice (with each
question's hint and the decision card's sized limits), the raise of the call limit the advice needs, and the call or
search limit a stop names as its way on. "View" („Ansehen“) or "Decide" („Entscheiden“) stays beside it; a key, a money limit, a note, a
dispute or a choice per question still opens the page (why: D-169). Clicking the title or the card opens the
project where its work waits. Once takes are finished, "Listen to the podcast" stands beside it. The card's „⋯“ menu holds:
- **Download the podcast** („Podcast herunterladen“) (ZIP);
- "Start a new version" („Neue Version anlegen“);
- **Delete project** („Projekt löschen“).

Why: D-161, D-185.

The card, the navigation and the header take a project's state from the same facts (why: D-160). Recordings made for
an earlier script, voice or audio setting stay playable and ask for nothing: the card reads „Podcast verfügbar · 19
Folgen · 19 von einem früheren Stand“ and the step "Recording" "Recordings ready · 19 older" („Aufnahmen vorhanden · 19 älter“). Only a published
episode without any recording asks for an audio approval („1 Folge hat noch keine Aufnahme.“, ▲ on "Recording").

The sidebar marks each place with the most urgent state of its pages:
- ● running;
- ! needs help;
- ‖ paused;
- ▲ to approve;
- ✓ done.

The page tabs give each page's state; a research plan waiting for approval shows its projection in hours there. The
strip at the top of the page names the job or its stop reason in one line, with stop, resume (only where it can help) and the jump to the page where something is to be
decided; running recordings are listed beside it. The strip keeps one line on every page of a wide screen, and a
screen reader hears the job's state when it changes, not every count (`#job-say`). Where the hold card
recommends fresh attempts, the header offers no plain "Resume" but the jump to the card. After a finished job of
its own (a chat, a check, a companion kit, recordings) the header names the project's state instead, such as „Podcast
verfügbar · 14 Folgen“. While a job runs, the line adds its time since the start, the calls
used of the limit ("Calls 120 of 750") and, for a run billed to a key, **Cost X of Y USD** („Kosten X von Y USD“:
money spent of the money limit, from the progress fields `cost_spent_usd` and `cost_limit_usd`; `cost_estimated_usd`
and `cost_unpriced_attempts` hold the part counted without a reported cost). Stopped recordings that share one reason
name it there, as in „14 angehalten: OpenRouter verweigert den Zugriff“, with **Resume all 14** („Alle 14 fortsetzen“) and, for a key stop,
a button to the "OpenRouter key" panel; until 2026-10-04 only the job list on the recording page named the reason. The browser tab shows ● for a running job, ▲ for a decision and ! for
a stop; the overview shows the number of waiting projects.

The collapsed **Engine room** („Maschinenraum“) at the bottom holds only telemetry, in this order (why: D-164); it and
the status brief order a run's calls by their number, so a run past call 999 shows its current call again:
**Status brief** („Kurzbericht“), the live output, the calls and money of the run, the times of the current call,
the run's text model with **Choose another provider for this job** („Anderen Anbieter für diesen Auftrag wählen“)
folded, and for research and script runs the **Production report** („Produktionsbericht“) (production report: calls, model time and share
per stage, the same numbers per prompt version, providers, stops per stage and approvals; `production_report.py`; a
research run's one stage broken down by step from its prompt versions, such as "Reading sources" („Quellen lesen“), "Web search",
"Reviewing answers" („Antworten prüfen“)). For a provider billed to a key it adds the USD billed, counted from every attempt's row in
`billing.json`, and the **attempts without a reported cost** („Versuche ohne Kostenangabe“). A running chat, check,
voice sample, expression or companion kit shows its progress there; finished, it leaves nothing. After recordings the
engine room shows the running ones' progress and the project's last research or script run; the recordings
themselves, their buttons, the stop reason and the run time stand on their pages and in the header. Its head is its
one toggle, and it stays closed when there is nothing to show. A connection check answers under "Connections" („Verbindungen“) beside
its button and a new voice sample under **New voice sample** („Neue Hörprobe“) on "Brief". Each step shows its own
job details: the research its question status with the plan approval, the script work its progress, the recording
the running and stopped recordings per episode.

Opening an existing project leads to the actual work step, also for a resumed job. After a step starts, the view
follows the flow; a page you open yourself stays open when the background work finishes. Project and page are kept in
the address, so back and forward in the browser switch between visited pages.
Navigation and reloading start no model calls and grant no approvals.

**An action belongs to its project** (why: D-241). A click captures the project it was made on; its later requests
and replies apply only while you are still on that project, and a poll older than the last applied reply is dropped,
so an approval or an upload never reaches, and a reply never redraws, a project opened in the meantime. The stop
buttons send the job they were shown for (`expected_job_id`); while another job runs, the server answers 409
`job_changed` instead of stopping it.

**An approval sends what its card showed.** Every approval card keeps the fingerprints of script, settings and music
and the list of episodes it was drawn with, and a click sends exactly those, without the episodes recorded or queued
since. A poll that brings another state redraws the card and clears its tick; after a refusal with 409 the page loads
the current state before it shows the message. A batch refused half-way says how many approvals went through. While a
request runs, the pressed button does nothing a second time.

**What you typed stays.** The page redraws only when what it shows has changed, and a redraw keeps typed text,
choices, ticks, chosen files, opened details, the scroll position and the keyboard focus. Drafts belong to their
episode or run: feedback typed for episode 3 is there when you come back from episode 4 and is never sent for another
one. They live in the open tab only and are dropped once the server has taken them. Style notes and the table of
spoken forms are saved over the state you typed them on, so another window's change is refused instead of overwritten.

### Stop reasons

When a job stops, its page shows a **hold card**: what happened, whether "Resume" can help and which button leads
on. The research shows it above the question status, the table of contents and the script work at the top of their
page, the recording in the episode's card, and the conversation as a chat reply. There are five kinds:

- **Stopped** („Angehalten“): "Resume" repeats the step and everything finished stays saved (time limit,
  connection error, your own stop; transient stops of research and script runs resume by themselves, see
  [Automatic resume](#automatic-resume)). When a step has used up its automatic corrections, including the series
  review's correction (`series_review_failed`), the card offers **Resume with fresh attempts** (continue with
  fresh attempts), but only when the run would accept them (`run_budget.fresh_attempts_available`) (why: D-101).
  The web search through Perplexity stops here with **Web search unreachable** („Websuche nicht erreichbar“) (web search unreachable:
  Perplexity failed or returned nothing) and **Search selection rejected** („Suchauswahl abgewiesen“) (search selection rejected: the model kept
  naming sources the search had not found; if it stops again, another text model helps); neither resumes by itself.
- **Waiting for quota** („Wartet auf Kontingent“): after the reset, "Resume" or the automatic resume. On the
  Anthropic key this is **Anthropic API rate limit** („Ratenlimit der Anthropic-API“), for the web search
  **Perplexity rate limit** („Ratenlimit von Perplexity“); the Studio resumes both by itself after a pause.
- **Needs setup** („Braucht Einrichtung“): first fix something outside the Studio (login, FFmpeg, OpenRouter credit),
  then "Resume". If an OpenRouter or Anthropic key is missing (**Anthropic key missing**, Anthropic key missing)
  or refused (**Anthropic key refused** („Anthropic-Key abgelehnt“), Anthropic key refused), the card holds the input field and resumes once
  the key is stored. **Anthropic credit used up** („Anthropic-Guthaben erschöpft“) asks you to top up the account in
  the Anthropic Console and is never resumed automatically; **Claude did not run on the API key** („Claude lief nicht über den API-Key“) (Claude did not
  run on the API key) asks for `claude update`. The web search through Perplexity has the same cards: **Perplexity key missing** („Perplexity-Key fehlt“) and **Perplexity key refused** („Perplexity-Key abgelehnt“) hold the input field,
  **Perplexity credit used up** („Perplexity-Guthaben erschöpft“) asks you to top up the Perplexity account. With "Automatic", an expired login or a too old Claude CLI stops the
  job only when the other subscription cannot continue either. Where the fix is another text model or audio provider,
  the card offers **Open settings**.
- **Your decision** („Deine Entscheidung“): research plan, blocked sub-questions or a higher call limit, for research
  and script runs alike; „… erhöhen und fortsetzen“ (raise … and resume) approves and resumes in one click, and the line under the button
  names every limit it raises with its new value. A budget
  stop names the limit it reached, model calls or search rounds (`job.stop.limit`, from the run's
  [manifest](ARCHITECTURE.md#run-folder-and-manifest)), and a sub-question whose web search ended on a run limit names
  whether the search rounds or the sources ran out (`block_cause`, [Run limits](RESEARCH.md#run-limits)), so the card
  offers the matching raise in either interface language; older runs carry neither, and the page then reads the
  German reason. A run
  billed to a key stops here with **Money limit missing** („Kostengrenze fehlt“) or **Money limit reached** („Kostengrenze erreicht“) (money
  limit reached): the card shows the money spent, a USD field with a suggested limit, never below what the run has spent plus what the
  projection still expects
  ([Raising a limit](BUSINESS_LOGIC.md#raising-a-limit)) and **Set a money limit and resume** („Kostengrenze festlegen und fortsetzen“) (set money
  limit and resume) or **Raise the money limit and resume** („Kostengrenze erhöhen und fortsetzen“); the limit applies to
  this run only.
- **Restart needed** („Neustart nötig“): this run cannot continue, for example after an unsupported review objection, a
  checkpoint that no longer fits, changed inputs or a permanently contradictory table of contents. The card offers no
  "Resume" but the way forward (research anew, new table of contents, redraft with a note, approve again) and says
  what stays readable. Until 2026-11-01 a teaching plan still incomplete after its corrections stopped here with
  **„Mit den offenen Punkten neu entwerfen“** (redraft with the open points); the teaching design ended with D-184. A
  script run begun with the writing prompt that has written an episode stops with `writer_retired`
  ([Runs begun before D-184](SCRIPTS.md#runs-begun-before-d-184)). **Local source outside the project** („Lokale
  Quelle außerhalb des Projekts“, `local_source_outside`) has no "Resume": it leads to the brief page and to starting
  the research over.

**No text provider ready** („Kein Textanbieter bereit“), stop code `subscription_required`, names both ways out, signing
in or an Anthropic key, and offers **Open settings**. **One passage was not spoken** („Ein Abschnitt wurde nicht gesprochen“),
stop code `speech_refused`, names the passage and leads to the reading page; it is never resumed by itself.

A step that ended without its results (`missing_outputs`) and a worker that could not be stopped (`worker_stop`)
offer "Resume" when there is a run to resume, and otherwise say to start the step again from its page. Every request
gets an answer: an unexpected error of the server answers 500 with `processing_failed`, and error answers name files,
never local folders. The rows of the connection check and the reader's refusals follow the interface language.

Messages appear in the [interface language](#interface-language). The Studio's own messages come from its catalogs;
in a pipeline message it replaces command-line hints, local paths and internal identifiers and, in a German interface,
translates the review texts the model gets in English. The pipeline's messages are German and are never translated
(why: D-152). The German interface shows them as they are; the English interface explains each by its stop code in a
plain sentence (D-200) and keeps the German original under **Technical details** („Technische Details“), where the
stop code and, wherever the Studio rewrote a message, its original wording are too; a refused request's notice quotes
the original after the sentence. A code without its own card appears as "Stopped" with its code. For
unexpected program errors and the log files see [Logs and diagnosis](OPERATIONS.md#logs-and-diagnosis).

A paused run stays visible when a conversation, a connection check, a voice sample or a run of another kind runs
afterwards; only a new run of the same kind replaces it. The Studio sets each kind aside in its own file,
`studio/paused_<kind>.json` with `research`, `script` or `audio` (why: D-102); the single `studio/paused_job.json` of
older Studios is still read. Automatic resumes and pre-approvals also apply to runs set aside. If a resume comes to
nothing, the paused run stays on the page with its decisions.

Saving the brief, host names, editorial notes or spoken forms while a run that depends on them rests (also a table of
contents awaiting approval) first shows a warning and a confirmation question, because that run cannot be resumed
afterwards ([Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding)).

If no answer arrives in the conversation, the chat names the reason and offers **Send again** („Erneut senden“); the
unanswered message is replaced, not repeated. When the conversation has used up its own call limit
([Budgets](BUSINESS_LOGIC.md#budgets)), **Raise the chat limit to …** („Gesprächslimit auf … erhöhen“) raises it.

### Deleting projects

**Delete project** on an overview card moves a resting project to `.studio/trash/`; the overview's
**Trash** („Papierkorb“) restores it with **Restore** („Wiederherstellen“). Running projects cannot be deleted.

### New versions

**Start a new version** in an overview card's **⋯** menu makes a podcast again from its
inputs with the current pipeline (`pla new-version <project>` from the command line; why: D-168). After a confirmation a
new project opens beside the old one, with the old one's brief, attachments, provided works (their old questions
cleared), other local sources, style notes, spoken forms and text, audio, execution and Jev choices, the project's own
audio choice included; a German project without a Jev choice gets today's default. Runs, research, scripts, recordings, exports, the setup conversation and the
project's own pre-approvals stay behind. The old version stays as it was and may keep running.

Versions are numbered per podcast in the project's `version.json`; from version 2 on the number stands beside the topic
in the overview, the sidebar and the page head (**„Version 2“**). The newest completed research run's sources come
along: until the new version has research of its own, its research page offers them as a starting library
(**„Die … Quellen aus Version 1 als Startbibliothek anbieten“**, preselected); see
[Starting library](RESEARCH.md#starting-library).

### WebMCP

When the browser offers WebMCP (`document.modelContext`), the page registers two optional tools:
`read_podcast_workspace` reads the selected project's topic, current step and job status, and `navigate_podcast_step`
shows one of the six steps. They cannot grant an audio or plan approval. They were checked in a test context, not in a
supported live browser (see V-23).

## Stopping and resuming

### Stopping a job

**Stop job** („Auftrag anhalten“) stops the worker process the Studio started, with its child processes and any model
processes started in parallel, on Windows, macOS and Linux; other jobs keep running. A worker that an earlier Studio
started and that survived its restart appears as "running outside this Studio" („läuft außerhalb dieses Studios“) instead
of interrupted; the Studio recognises it by process ID and process start time and can stop it too (why: D-103).
Without this record, the page says that it ends by itself.

While a worker runs, it keeps the computer awake: on Windows through `SetThreadExecutionState` (the display may turn
off), on macOS through `caffeinate` (why: D-104). The server does the same while a stopped run waits for its
[automatic resume](#automatic-resume): a quota reset, the pauses of 10, 30 and 90 minutes, a code update or the login
check, so a reset at night is not lost to sleep (why: D-239). `PLA_KEEP_AWAKE=0` and `CI` switch both off (see
[Environment variables](CONFIGURATION.md#environment-variables)).

What a stop keeps and what "Resume" reuses is in
[Runs, resume and input binding](BUSINESS_LOGIC.md#runs-resume-and-input-binding). Closing the browser ends no job.
After the worker ends, the running stage is saved as interrupted and resumable too. Complete script drafts and reviewed
versions stay available under "Read scripts", and the display claims no model call still running. Budget counters,
approvals and completed intermediate results are kept; opening the Studio does not restart the job.

If a worker reports nothing new for more than five minutes, the job's page says so; Qwen counts each spoken segment,
and loading its speech model may take 15 minutes. If a worker ends without a result, for example after a crash, the
Studio sets its run back to resumable and shows the last lines of its error output (`<project>/studio/stderr/<job>.log`)
under "Technical details", filtered for credentials (see
[Credentials in traces, diagnostics and logs](SECURITY.md#credentials-in-traces-diagnostics-and-logs)).

### Automatic resume

A problem with one project, such as a `project.yaml` that cannot be read, is logged and skipped; the scheduler goes on
with the other projects.

The open Studio server resumes some stops by itself, at most three times in a row without progress
(`studio.MAX_AUTO_RESUMES`): the count starts again with your own "Resume" and, since 2026-10-07, once a resumed
job got an answer from its model (why: D-155).

- **Quota.** A research, script or Qwen job paused by a subscription limit resumes at the reset of the subscription
  that ran out; without a known reset, after the waiting times in [Text providers and model selection](BUSINESS_LOGIC.md#text-providers-and-model-selection).
  A rate limit of the Anthropic API (`anthropic_rate_limit`) or of Perplexity (`perplexity_rate_limit`) names no
  reset and waits these times too. Exhausted credit (`openrouter_credits`, `anthropic_credits`, `perplexity_credits`)
  and a refused key are never resumed by themselves (`studio.NO_AUTO_RESUME`): only a top-up or a new key helps.
- **Transient technical stops.** Research and script runs stopped by a transient technical error (time limit, call
  without output, failed Claude or Codex call, Claude answer in the wrong format, OpenRouter unreachable or
  unavailable, the Perplexity search unreachable; since 2026-10-07 also a research call without an observable web
  search, `search_not_observed`, which the call itself repeats once first, and an answer without a readable result,
  `invalid_model_output`; `studio.TRANSIENT_STOPS`) resume 10, 30 and 90 minutes after the stop
  (`studio.TRANSIENT_BACKOFF_MINUTES`) (why: D-105, D-155). A correction loop that spent its attempts on answers it
  rejected is not transient: it takes fresh attempts ([Pre-approvals](#pre-approvals)).
- **After a code update.** A research or script run stopped on a saved state the code no longer reads
  (`invalid_research_checkpoint`) or on an unexpected program error (`processing_failed`) resumes once as soon as the
  Studio's code has changed after the stop (`studio.CODE_UPDATE_STOPS`); a stop after that resume waits for the next
  update (why: D-155).
- **Login.** A research or script run stopped for an expired subscription login (`authentication_required`) resumes
  once the login works again: while the project could start, the Studio checks the run's subscription logins at most
  every five minutes (`studio.LOGIN_CHECK_SECONDS`) with the CLIs' own status commands, without a model call. Logging
  in stays yours ([Check the subscriptions](OPERATIONS.md#check-the-subscriptions); why: D-155).

The hold card names the time and the attempt and says when the attempts are used up. Exhausted OpenRouter, Anthropic
or Perplexity credit and a refused key do not come back by waiting (`studio.NO_AUTO_RESUME`); the Studio never resumes
these, decisions or limits by itself, a money limit included, and an expired login only after the check above. Fresh
attempts and a higher call limit without asking come only through the [pre-approvals](#pre-approvals). No automatic resume passes the research plan approval
([Human approvals](BUSINESS_LOGIC.md#human-approvals)). Conversations, voice samples and Gemini episodes are not
resumed automatically, and the Studio announces nothing there; for missing voice samples see
[Gemini via OpenRouter](AUDIO.md#gemini-via-openrouter).

### Pre-approvals

Under "Without asking" on the settings page, **Fresh attempts per run** („Neue Anläufe je Lauf“) and **Raise the call limit per run** („Aufruflimit erhöhen je Lauf“) set what the Studio may give a stopped run by itself. The job summary
on "Brief" shows them; a hold card announces when one is about to be used. A new workspace, without saved settings
and without a project, shows 2 fresh attempts and 250 extra calls there and gives them to its first project; existing
workspaces keep theirs (why: D-155). While the workspace settings set pre-approvals, the route that would set a
project's own (`allowances`) refuses. The choices, when the scheduler applies them and which decisions always stay
yours: [Pre-approvals](BUSINESS_LOGIC.md#pre-approvals) and [Budgets](BUSINESS_LOGIC.md#budgets).

### Research decisions and limits

- **Research plan.** Every Studio research job waits before the first sub-question until you click
  **Approve plan and start** („Plan freigeben und starten“). The card says in one sentence what the plan needs in
  sub-questions, hours, calls, sources and search rounds; when its limits do not suffice, the button is **Approve plan and raise limits** („Plan freigeben und Limits anheben“) and raises only the limits that fall short, then
  approves and starts (why: D-155); see
  [Scope check and plan approval](RESEARCH.md#scope-check-and-plan-approval) and, for the gate rule,
  [Human approvals](BUSINESS_LOGIC.md#human-approvals).
- **Blocked sub-questions.** The "Research" page shows each guiding question's review state and offers the decisions a
  blocked sub-question needs (the advisor's recommendation, **Try again** („Noch einmal versuchen“), accepting a gap,
  raising an exhausted limit, disputes in the overall review, access gaps, finishing with remaining objections); see
  [Blocked sub-questions and decisions](RESEARCH.md#blocked-sub-questions-and-decisions).
- **One sentence and a recommended button.** Each decision card (advice, access gap, dispute, finishing with remaining
  objections, table of contents, audio approval) opens with one plain sentence on what the choice
  means and highlights the recommended button; the alternative stays beside it, nothing is preselected and nothing runs
  on a timer, so the decision stays yours (why: D-155). An access gap recommends **Upload the work** („Werk hochladen“)
  when the work is on the list of missing works.
- **Raising limits for blocked questions.** When the source limit is reached or the search rounds run out, the card
  proposes a raise sized to the open questions: open questions times the higher of the plan's and the run's measured
  sources or rounds per sub-question (the measured rate from three verified questions on), a quarter more, at least one
  above the limit; without rates it offers +40 sources and +6 rounds. With retry advice the button **Raise limits and adopt recommendations** raises sources and rounds (and calls, if the
  advice would not fit), adopts the retries and resumes; without advice **„Limits auf … anheben“** (raise limits to …)
  only raises.
- **Jev.** Under "Gap probe" („Lückenprobe“) in the job summary on "Brief", **Add Jev** („Jev dazunehmen“)
  and **Switch Jev off** („Jev ausschalten“) switch Jev in this project's gap probe on and off; see
  [Gap probe](RESEARCH.md#gap-probe).
- **Starting library.** "Start the research anew" („Recherche neu beginnen“) preselects offering the previous research's
  sources as a starting library, and so does the first research start of a [new version](#new-versions) for the old
  version's sources; see [Starting and resuming](RESEARCH.md#starting-and-resuming).
- **Adding questions.** When focus questions were added to the brief since the finished research, the research page
  names them and offers **Add the new questions** („Neue Fragen nachtragen“): a run that researches only them and
  keeps the answered sub-questions and every source; its plan card says so. The setup chat appends new questions and
  leaves the existing ones as they are, which this needs; see
  [Adding questions to a finished research](RESEARCH.md#adding-questions-to-a-finished-research).

### Table-of-contents corrections

The Studio corrects a contradictory table of contents automatically up to three times
(`script_checks.MAX_PLAN_REPAIRS`), working on the existing draft. The correction gets concrete details about swapped
foundations and scenes; the source check and the order stay binding. Draft and correction state are saved, so a resume
after an interruption picks up from there without resetting the correction limit.

### Restart after an update

The page reloads `app.js` on every visit, but the server and its scheduler keep the code they started with. If the code
has changed since, the top of the page shows "The Studio has new code" („Das Studio hat neuen Code“) with **Restart as soon as nothing is running** („Neu starten, sobald nichts läuft“). The Studio then waits until no job and no recording
runs, ends itself and restarts in the background with the same working folder and port, without a browser window.
Once the restart is requested it starts no new work (the user's decision of 2026-11-14; why: D-238): a start of
yours is refused (`studio_restarting`), and queued recordings and revisions, automatic resumes and pre-approvals wait
for the new server; taking the restart back restores the scheduling. The new server takes over queued recordings and
scheduled resumes; the page reconnects by itself.

The new server loads the keys from the credential store (D-167). Only on a system without one, a key stored in the Studio (OpenRouter, Google, ElevenLabs, Anthropic, Perplexity or CORE) lived only in the old server's memory and must be entered again
([Times and connection](#times-and-connection)); until then queued Gemini episodes show "waiting for the Google key" („wartet auf den Google-Key“)
or "waiting for the OpenRouter key" („wartet auf den OpenRouter-Key“) instead of waiting for a free slot.

While a key is missing but something needs it, every page shows **Google key missing** („Google-Key fehlt“), **ElevenLabs key missing** („ElevenLabs-Key fehlt“), **OpenRouter key missing** („OpenRouter-Key fehlt“),
**Anthropic key missing** or **Perplexity key missing** at the top, also on a page loaded fresh after a
restart (`Studio.key_reminder`, `studio.key_needs`): Gemini through Google (Google key), ElevenLabs (ElevenLabs key, need
`elevenlabs_audio`), Gemini through OpenRouter, Jev
in the gap probe or an OpenRouter text model (OpenRouter key), Claude on the API key (Anthropic key, need
`anthropic_text`), or the web search "Through Perplexity" (Perplexity key, need `perplexity_search`), each with its
projects and what happens without the key (Gemini recordings wait; new script runs search gaps by words only, or stop
where Jev was switched on by hand; OpenRouter jobs and jobs with Claude on the API key stop; research and
supplementary research stop as soon as they search). The notes fold into one line, such as „2 Keys fehlen ·
Google-Key (Gemini-Vertonung über Google) · OpenRouter-Key (Jev in der Lückenprobe)“; opened, each names its projects
and what waits and holds a field for its key; on the settings page, where the note stands too, it points to the key's
panel (why: D-161). On the
recording page the only key field is the one in the approval card; the batch approval and the queue point to it. A
stored key ends its note at once. If the new server
fails before its
own log starts, the reason is in `.studio/relaunch.log` (why: D-117). The old server's console window can then be
closed. See also [Update the Studio](OPERATIONS.md#update-the-studio).

## Progress and telemetry

### Times and connection

During the script work the header shows the run time since the start or resume, and the engine room the duration
of the current model call and the age of the last saved model result. Ages beyond an hour read in hours, beyond two
days in days. "Last change in the run" („Letzte Änderung im Lauf“)
says when the run itself last saved something.

If the Studio server does not answer for more than 30 seconds, the Studio marks the display as the state of a given
time, the header shows "No connection" („Keine Verbindung“) and the run indicator stops pulsing; this does not mean the
model crashed. If the running server rejects a request, its message appears instead of a connection notice. Every
answer names the running server instance: after a server restart the page reads session and key state again at the
next poll or click and says when an OpenRouter, Google, ElevenLabs, Anthropic or Perplexity key stored earlier was lost with the
old server.

The page never polls twice at the same time: a project page every 2.5 seconds, the overview every 10 seconds and a
hidden tab once a minute (the last two are `POLL_MS` in `web/app.js`); a tab that becomes visible again polls at once
(why: D-106). One poll request may take at most 30 seconds (`POLL_MS.timeout`): a poll the server or the network
never answers shows "No connection", and the next poll runs as planned. A project page polls `/api/projects/<id>/status`: the page without research, outline, episodes and
script previews, its jobs without the stages' output hashes, plus `content_version`, a fingerprint of those parts. Only
when the fingerprint or a job changes does it load the whole project (why: D-159); measured on 2026-10-07, 37 to
84 KB per poll instead of 2.5 to 3.7 MB. Everything else a poll brings (queues and holds,
provided works, music, keys, the server's note) is drawn when it differs from what the page shows; until 2026-12-23
only a list of fields was, and the rest stayed old until a job changed. The overview builds each project card from a few cached file reads instead of
the full project page, with the running and stopped recordings only (why: D-107, D-159). Short file access errors are
retried at the next poll.

During a research, its page shows **Next step** („Nächster Schritt“): that there is nothing to do, with the current
step and its usual duration. The review loop reports each step in the activity line (review part, verdict,
assignment part, incorporation block, evidence correction, repeated attempt), and from the overall review on, the
research card names the review round and the number of reopened sub-questions.

### Status briefs

During research and script work the run writes short summaries of the logged activities and saved results under
`runs/<run_id>/status_reports/`; the engine room shows the newest as "Status brief". The run checks for changes every
three minutes (`status_summary.INTERVAL_SECONDS`); without new data a notice appears instead of another model call.
Each provider writes the brief with its own cheaper model at `low` (`status_summary.STATUS_MODELS`, listed under
[Providers and models](PRODUCT.md#providers-and-models)); the main model stays unchanged. The brief names no invented
remaining times and treats drafts explicitly as unreviewed.

These small extra calls use the subscription or the OpenRouter credit. They have their own visible counter (at most 100
per run, `status_summary.MAX_CALLS`), a time limit of 90 seconds (`status_summary.SUMMARY_TIMEOUT`), and pause after
three consecutive failures; the production budget stays unchanged. The brief is written in the
[interface language](#interface-language) its job started in (prompt version `studio_status.v2-ui-language`), while
the facts the model reads stay German; a brief in another language than its job's is written anew at the next check
(why: D-152). A run on the Anthropic API key gets no brief: the
"Status brief" reads "off, because this run bills the Anthropic API key" („aus, weil dieser Lauf über den Anthropic-API-Key abrechnet“) (off, because this run bills the
Anthropic API key; state `off`, reason `billed_text`), since its calls would bill the key outside the run's money
limit (why: D-149). A failure of the status model does not stop the
job. When the job is stopped or ended, its status process ends too; older reports stay readable, and a stopped run's
brief never reads "being written" („wird gerade erstellt“). The brief stands first in the engine room; the small model's
name shows on pointing at its age.

### Current research task

Next to the brief, **Current research task** („Aktueller Rechercheauftrag“) shows the concrete question, the work order
given to the model, the last saved reading result and existing review objections. **Material and checkpoints** („Material und Prüfpunkte“) lists the text passages provided, with source titles and pages, and the completion criteria.
Search hits are listed separately, because a hit is not yet read evidence. The view comes from each call's
`calls/call_*/work_context.json`; for calls started without one, it is reconstructed from the saved question status
and marked as such.

### Activity ages

The display distinguishes the age of the last content message from the model, of the last connection event and of the
last saved answer; reloading the progress data does not count as model activity. After three minutes without a content
message the waiting time is highlighted, without claiming a crash. Logged connection problems and retries, and
completed work steps without new evidence, are named separately. This local evaluation makes no extra model calls and
changes no research results or budgets.

### Live output

Under **Live output · last 20 messages** („Live-Ausgabe · letzte 20 Meldungen“) the engine room shows up to 20 readable
messages, expanded while the job runs; a stopped run folds them under **Last work steps** („Letzte Arbeitsschritte“).
Consecutive lines of one call at one moment share one head with time and sub-question or episode; plain live text
carries no kind label, a reasoning summary, a work step or a technical note does (why: D-164). Structured answers are reduced to their content as they arrive, for example „Vorhandene
Quellen durchsuchen“ (search existing sources), „Suchbegriff: …“ (search term: …) or „Einordnung: …“
(classification: …); empty fields, brackets, internal IDs and technical parameters are hidden. From Codex only public
reasoning summaries are shown, no raw or encrypted internal reasoning; which stream events each adapter delivers:
see [Text provider adapters](ARCHITECTURE.md#text-provider-adapters).

The display follows at the next Studio status poll, normally within a few seconds. Streaming does not guarantee
immediate output: while the model sends no visible text, the last confirmed state stays on display. The complete
answer is validated and saved only after the final event. A dropped connection takes over no partial answer and starts
no hidden retry.

The shared ring buffer `runs/<run_id>/model_trace.json` holds at most 20 lines in total, also with parallel calls
(`model_trace.MAX_LINES`). Older lines are replaced and long ones shortened; credentials are removed before saving
([Secrets and keys](SECURITY.md#secrets-and-keys)). Finished, validated research and script results are saved as
usual. Intermediate states in the live window are unreviewed and grant no approval.

Receiving and readable progress are shown separately. When fragments keep arriving but no new readable text has
appeared for at least a minute, the Studio says so explicitly. Hidden JSON fields and format data do not count as new
content. This can hide an output loop; an active connection alone does not prove that the research progresses. New
calls also log character and whitespace counts, without saving the raw fragments.

### Diagnostics

Each call keeps cleaned technical diagnostics that survive a timeout or abort, and an answer the response contract
rejected next to its failure record ([Run folder and manifest](ARCHITECTURE.md#run-folder-and-manifest)). Calls started
before this recording existed have none of these records; earlier traces cannot be reconstructed. Log files and
failure tracebacks: [Logs and diagnosis](OPERATIONS.md#logs-and-diagnosis).

## Sequential or parallel

Under "Execution" on the settings page, text work ("Text drafting" („Textausarbeitung“)) and recording ("Recording") are set to
sequential or parallel separately. Parallel text means at most five independent research sub-questions at a time
(`execution.MAX_PARALLEL_TEXT`) and, in a script run that writes several episodes, at most five episodes at a time in
the story agent's and the review stage (also across the subscriptions); the series review's correction revises all
affected episodes of a round at once. The teaching stage prepares one episode after the other, and the Studio writes a
series in order, with the same overlap whatever the mode ([Writing the episodes](#writing-the-episodes)).

How sub-questions wait for their prerequisites: [Independent sub-questions in
parallel](RESEARCH.md#independent-sub-questions-in-parallel). The mode is stored when a job starts, and resuming keeps
it; the default is sequential. Provider limits and the approved model-call budget still apply.

The job status names all running sub-questions (for example „5 Teilfragen in Arbeit: …“ (5 sub-questions in
progress: …)) and marks them in the question list. When several model calls run at once, the page names each with its
sub-question and duration, and every line of the live output carries its sub-question or episode. The script work
page shows all episodes in progress with their time. If one sub-question or episode stops, the others still finish
their running step; the page says so meanwhile, and only then does the job stop. After the stop no sub-question counts
as in progress; started ones continue on resume.

Parallel Gemini recording, its limits and the audio queue:
[Parallel recording and queue](AUDIO.md#parallel-recording-and-queue). A stopped episode stays visible in header,
navigation and overview while the others keep recording, and can be resumed in a free slot beside them. A stopped text
job instead waits until the recording is finished; the page says so instead of offering a button that would fail. The
recording page adds finished takes without rebuilding a running player.

Text jobs run one at a time per project, and at most three projects work at the same time
(`studio.MAX_PROJECT_JOBS`). Qwen records one episode at a time, and only in one project at a time, because it needs
the local graphics card. A worker that an earlier Studio started and that still runs takes its place too, in the count
of projects and in ElevenLabs' limit of requests at a time. The locks that protect a recording and what an episode's stop button ends:
[Parallel recording and queue](AUDIO.md#parallel-recording-and-queue). Project and job states are stored under the
respective project.

## Review notes on the reading page

The reading page of a published episode has a collapsible field **Review notes** („Hinweise der Prüfungen“). It shows
what the reviews said but did not block: the limitations each review gives its own verdict, the explanation gaps the
reviewers classified as not necessary, with their reasoning, and the deterministic notes about repeated definitions,
repeated references to invented examples, a long cold open and excess length. None of this prevents publishing; it is
reading material for your review.

An episode published by a narrated run before 2026-11-01 still leads with its narration review's scores („Spannung
6/10 · Interesse 7/10 · Erzählweise 5/10“) and lists under **Narration review** („Narrationsprüfung“) what it left open and the stories
the material did not hold, each with its category, problem, correction and segments (`studio_scripts.review_notes`:
`narration` and `narration_scores`); its reader, editorial and teaching review notes stay as well. The narration
review ended with D-184; an episode written since has the story agent's critiques in its quality report instead
([Outputs of an agent episode](SCRIPTS.md#outputs-of-an-agent-episode)).

## Downloads

On the "Recording" page, under "Listen to all finished episodes", **Download the whole podcast** („Gesamten Podcast herunterladen“) offers a ZIP with the individual MP3s in episode order: the most recently published takes including all
parts, without new speech generation or conversion. The ZIP carries a shortened podcast title; inside, files are named
`Folge 01 - Episodentitel.mp3`, with several parts extended by `Teil 01 von 02`. The podcast title is not repeated
inside, so ZIP folder and file name together stay short when unpacking on Windows. Single downloads also get a short
podcast title. Every overview project card offers the same ZIP as "Download the podcast" once one episode is
recorded. Long titles are shortened at word boundaries where possible; umlauts are kept, and no ellipsis is appended.

The names follow the project's content language, not the interface language (why: D-153). A German project's names
are the ones above and end the ZIP's name in `Alle Folgen` or `2 von 6 Folgen`; an English project's files read
`Episode 01 - Title.mp3` and `Part 01 of 02`, and its ZIP ends in `All episodes` or `2 of 6 episodes`. The server
sends these names with every download, and the project page and overview cards carry them for their links
(`download_names` per episode, `download_zip`; the page builds German names itself only for an older server). Where an
English word is longer, that much comes off the title, so a name keeps its length
([Languages](ARCHITECTURE.md#languages)).

An episode whose companion kit was made for exactly the recording in the ZIP also brings its kit as
`Folge 01 - Begleitmaterial/` (`Episode 01 - Companion kit/` in English) with `description_short.txt`,
`description.txt` and `sources.md`. The whole podcast's kit, while it covers exactly the published episodes and their
latest recordings, comes as `Begleitmaterial Podcast/` (`Podcast companion kit/`) with `description_spotify.txt`,
`description.txt`, `sources.md` and `transcript.md`, the transcript of every episode.

**Companion material** on the "Recording" page shows, per episode, the short description and the
episode description for Spotify and Apple Podcasts, each with **Copy** („Kopieren“), the character count against the
4,000 allowed and how many sources fit into the text. **Create the companion kit** („Begleitmaterial erstellen“) makes it, **Rebuild** („Neu zusammenstellen“) takes the newest recording's chapters without a new model call, **Reword** („Neu formulieren“) asks the text model again, **For all episodes** („Für alle Folgen“) does every episode. How the kit is made:
[Exports and listening sheet](AUDIO.md#exports-and-listening-sheet) (why: D-139).

**Companion kit for the podcast** („Begleitmaterial für den Podcast“) below it does the same for the whole podcast:
the podcast description for Spotify (with the AI notice, against its 600 characters) and for Apple Podcasts (against
its 4,000), each with **Copy**, how many episodes the
transcript covers and how many of them are recorded, and how many sources the list holds; transcript and sources lie
in `publish/` and in the ZIP. **Download transcript** („Transkript herunterladen“) and **Download sources** („Quellen herunterladen“) fetch `transcript.md` and
`sources.md` on their own, without the MP3s of the ZIP (`/download/<project>/kit/<file>`, named
`Podcasttitel - transcript.md`). The route serves only the four files the ZIP carries and only while the kit is
current; otherwise it refuses with `missing_kit`. **Create the podcast's companion kit** („Begleitmaterial für den Podcast erstellen“) makes it with one text-model call,
**Rebuild** takes the newest scripts and recordings without a new call, **Reword** asks
again. After a new recording or script the panel says the kit is outdated and offers the rebuild (why: D-165).

For an incomplete series the link reads **Download the finished episodes · ZIP · 2 of 6 episodes** („Fertige Folgen herunterladen · ZIP · 2 von 6 Folgen“). Older script or voice states stay marked as such. If a file of a published episode
is missing, the ZIP download aborts with an understandable message instead of silently leaving parts out.

The ZIP is built only for the download and then removed from temporary storage; meanwhile the top of the page shows
"The ZIP is being assembled" („Das ZIP wird zusammengestellt“), and a refusal appears as a message. Research and script
work write no takes, so the ZIP and single downloads stay available during such a Studio job; only during a Qwen
recording or a command-line run does the download wait.

A download holds the project only while the ZIP is built or the file is opened, not while it is sent: until 2026-12-23
a slow or paused download on a phone kept every start, save and automatic resume of the project waiting for its end. A
download that takes no data for ten minutes (`studio.STALLED_DOWNLOAD_SECONDS`) is ended.
