# Noemia User Manual

**English** | [日本語](MANUAL.ja.md)

Installation and start-up are covered in the [README](../README.md). This
manual explains how to use Noemia once it is running, one part of the screen at
a time.

1. [Screen layout](#1-screen-layout)
2. [Talking](#2-talking)
3. [Pointing with the cursor (hover)](#3-pointing-with-the-cursor-hover)
4. [Pinning with a click](#4-pinning-with-a-click)
5. [Moving the map (scroll, zoom, layouts)](#5-moving-the-map-scroll-zoom-layouts)
6. [The right-hand window: figures, tables, videos, pages and zooming](#6-the-right-hand-window-figures-tables-videos-pages-and-zooming)
7. [The dock: stowing and restoring](#7-the-dock-stowing-and-restoring)
8. [Reading the reference shelf (right column)](#8-reading-the-reference-shelf-right-column)
9. [Left pane: summary, utterances, key points, background tasks](#9-left-pane-summary-utterances-key-points-background-tasks)
10. [Things you can ask for by voice](#10-things-you-can-ask-for-by-voice)
11. [Bringing in documents (drag and drop, paste)](#11-bringing-in-documents-drag-and-drop-paste)
12. [Ending, saving and resuming a session](#12-ending-saving-and-resuming-a-session)
13. [Configuring theme.yaml](#13-configuring-themeyaml)
14. [When something goes wrong](#14-when-something-goes-wrong)

---

## 1. Screen layout

```
┌─ Header: Topic │ 👁 gaze │ Reasoning │ 🎤 ⏸ │ Layout │ Auto fit │ Fit view │ 0:00 │ End session ─┐
├────────────┬──────────────┬────────────────────────────────┬──────────────┤
│ Summary    │ Topic        │                                │ References   │
│ (minutes)  │ • point 1    │          Concept map           │ ▶ video      │
├────────────┤ • point 2    │     (cursor = pointing)        │ 📄 paper     │
│ Utterances │ • point 3    │                                │ 🖼 figure    │
│ AI / you   │              │          ┌──────────────────┐  │              │
│            │              │          │ Right window     │  │              │
│ Tasks ✓    │              │          │ (figure/table/   │  │              │
│            │              │          │  video/page)     │  │              │
├────────────┴──────────────┴──────────┴──────────────────┴──┴──────────────┤
│ Dock ("Related"): 🧩 diagram │ 📊 table │ ● parked concept │ ● …            │
└─────────────────────────────────────────────────────────────────────────┘
```

- The **map in the center** is the main view. Concepts appear as nodes while you
  talk and relations appear as lines. The yellow node is the **current topic**
  (always exactly one).
- **Left**: the conversation record (append-only summary on top, utterance
  bubbles below). The next column shows the **current topic and its key points**.
- **Right**: the reference shelf. Papers, videos and examples found by search and
  figures cut out of your documents appear as cards.
- The **right window** is where figures, tables, videos and web pages open large.
  The map slides left while it is open.
- The **dock** at the bottom holds concepts that left the center and displays
  you stowed, as chips.

**Color convention** (everywhere on screen): **white = you, blue = the AI,
gold = both of you looking at the same thing**. Node rings, key-point frames,
card frames, utterance bubbles and the waveforms all follow it.

## 2. Talking

When the browser opens, **just speak**. No buttons are needed.

- **End of turn is detected automatically** (server-side voice activity
  detection). Pause briefly and the AI answers.
- **You can interrupt at any time.** If you start speaking while the AI talks, it
  stops immediately and listens. The AI never interrupts you.
- **Silence does not stall the conversation.** If neither of you has spoken for
  a dozen seconds or so, the AI briefly continues on its own (its view, an angle
  not yet raised, a question picked from the key points or your pins). If you do
  not answer, it waits longer and stops after two attempts. The threshold is
  `session.silence_prompt_sec` in theme.yaml (0 disables it).
- **Subtitles**: the AI's speech runs along the bottom at the pace of the voice
  (on by default). For long replies only the part being spoken is shown.
- **Audio controls in the header**

| Control | What it does |
|---|---|
| 🎤 | Mute your microphone (red, slashed). The AI is told you are muted, so it does not ask "can you hear me?". If you speak while muted, **Mic is muted** blinks in red at the bottom. The waveform next to it moves only while you speak |
| ⏸ | Pause the AI's voice. The **whole conversation clock** pauses: subtitles, map and key points stop with it and resume from the same place when you press again. Speaking un-pauses automatically. The waveform moves only while the AI's voice is actually playing |
| ⌘S (Ctrl+S) | **Freeze everything**: microphone, AI voice and screen updates. Press again and the updates that arrived meanwhile are applied at once. A beep (high→low = frozen, low→high = resumed) confirms it |
| Reasoning low / mid / high | Thinking depth of the voice model, switchable mid-conversation. Higher gives deeper answers and a longer pause before it starts speaking |
| Notify | Sound for finished background work (chime / voice / none). Hidden by default; `header.announce_switch: true` in theme.yaml shows it |

What you can **ask for by voice** is listed in [section 10](#10-things-you-can-ask-for-by-voice).

## 3. Pointing with the cursor (hover)

The cursor is your **finger**. Rest it on something for **0.35 s** and the AI is
told "the user is pointing at this". The 👁 in the header shows the target.

**What can be pointed at**

| Target | Where |
|---|---|
| Concept node | the map |
| Parked concept | a chip in the dock at the bottom |
| Key point | an item in the bullet list (second column) |
| Reference | a card on the right shelf (video, paper, figure, …) |

**What pointing does**

- **Demonstratives work.** "Tell me more about this point", "What do you think
  of that?", "Play the earlier video": no names needed. "This", "that", "here",
  "the earlier one" and questions with no subject all resolve to the target.
- **The target is remembered for 20 s after the cursor leaves.** People point
  first and speak afterwards, so it is fine if the cursor has moved on by the
  time you talk.
- **A pointed node never disappears.** It is protected from decay and from being
  parked in the dock, and a soft glow appears behind it.
- **Dwell on the same thing for 3–4 s** and the AI may ask "you're pointing at
  '…', shall we look at it?".
- **Joint attention.** When your cursor (white frame) and what the AI is
  currently mentioning (blue frame) land on the same thing, it turns **gold**.
  The AI is told you are looking at the same thing and builds on it.

**Notes**: a card you merely pass over on the way to the map does not count (the
0.35 s dwell is required). Moving the cursor out of the window releases the
target. Hovering alone does not move the topic of the map; topics move through
conversation.

The "Gaze" toggle in the header (shown with `header.gaze_switch: true`) displays
"cursor: what is under the cursor" and "AI: what was sent to the AI" at the
bottom left.

## 4. Pinning with a click

**Click a node on the map** or **a key point in the bullet list** to attach a 📌
pin (click again to remove it).

A pinned point:

- **Never leaves the map.** Decay, pruning and the node cap do not touch it; only
  your click removes it.
- Shows a **dashed ring and a 📌 before its label** on the map, and a 📌 on the
  bullet.
- Is brought up by the AI when the discussion relates to it ("this also connects
  to '…', which you pinned").
- Is **always included** when you ask for a summary or a note, and ends up in
  `summary.md` under "⭐ especially important points".

Also:

- In outline mode, **clicking a group box** pins its heading, for "I want to
  focus on the discussion in this box".
- Points you emphasize by voice ("this is important", "that angle matters",
  "that's interesting") may be pinned automatically. The effect is identical to a
  manual pin and only a click removes it.
- A node with a URL (a loaded paper or page) opens its source on
  **double-click**. Single click is the pin.

## 5. Moving the map (scroll, zoom, layouts)

| Action | Effect |
|---|---|
| Drag the background | Pan |
| Mouse wheel / trackpad | Zoom |
| `+` / `-` keys | Zoom in / out (Google Maps style) |
| Arrow keys | Pan up / down / left / right |
| **Fit view** button | Return instantly to a view that contains every node |
| **Auto fit** | When new nodes overflow the screen, re-fit automatically (on by default) |

Dragging or zooming yourself does not switch auto fit off. Your viewpoint has
priority for about 15 s; after that, or as soon as the graph grows beyond the
screen, automatic fitting resumes. Zooming out stops when the whole graph is
about half the screen.

**Layout** (select in the header; the choice is saved with the session and
restored by `--resume`)

| Mode | Character |
|---|---|
| Network | Force-directed. Only the neighborhood of the current discussion stays in the center; the rest parks in the dock. Relation lines are most readable here |
| Mind map | One tree rooted at the topic, growing left and right. Placed nodes never move (append-only) |
| Rightward | A tree that grows only to the right, like writing on a whiteboard. Several roots are allowed |
| Clusters | No tree. Points appear independently and get connected when relations form. Unrelated topics are not forced together |
| Outline | Headings → sub-items as indented groups. No lines; membership is shown by faint boxes. The separate "key points" column is folded into the map in this mode |

The whiteboard modes (mind map, rightward, clusters, outline) avoid moving what
has been placed. When too much accumulates, the oldest untouched rows retire to
the dock (`graph.board_max` in theme.yaml sets the cap).

**Reading the map**

| Appearance | Meaning |
|---|---|
| Fill color | Type: yellow = topic / blue = sub-topic / green = concept / pink = question / purple = assumption / orange = uncertainty / red = disagreement / gray = term / beige = document |
| Circle / rounded square | Born in the conversation / brought in from outside (document, URL) |
| Size | Whether it is the current focus (about twice as large) |
| Line width | How many times the pair was linked (thicker = backbone of the map) |
| Text on a line | Relation type (support / example / contrast / premise / means / result / related). Shown around the focus only |
| White ring / blue ring | A concept you / the AI just mentioned (fades after 5 s) |
| Dashed ring + 📌 | Pinned |
| Soft glow behind | Pointed at by your cursor |
| Gold | Joint attention |
| Image inside a node | A video thumbnail or document figure attached to the matching concept |
| Children inside a frame | Containment. The "Nesting" toggle switches the frames on and off |

Right-click → "Send to the dock" is described in [section 7](#7-the-dock-stowing-and-restoring).

## 6. The right-hand window: figures, tables, videos, pages and zooming

Figures, tables, diagrams, videos and web pages all open in the **same window on
the right** (one at a time). The map slides left while it is open and returns
when it closes. The window width is `figure.left` in theme.yaml (its left edge;
smaller is wider).

**How things open**

| How | Examples |
|---|---|
| Click a reference card | Videos play in place, papers open as PDF pages, web pages open live, figures open enlarged |
| Ask by voice | "Show Figure 1", "Show page 3", "Play that video", "Draw a diagram", "Put that in a table" |
| The AI on its own | Key points before a list, explanatory diagrams and tables, SVG figures by the background artist, a summary diagram when a discussion settles |

**Inside the window**

| Action | Effect |
|---|---|
| Wheel over a figure, diagram, table or SVG | **Zoom** (0.5×–4×). The overflow scrolls inside the window |
| Wheel while a document is paged | **Turn pages** (down = next, up = previous). `⇅ 3 / 12` shows the position. To zoom instead, use ⌘/Ctrl + wheel (trackpad pinch) |
| Wheel on a figure opened from a figure card | **Step through the figures** of the same document (shown as Fig. 2 / 5) |
| Click the displayed image | Open the source (paper, original page) in a new tab (disabled while paging) |
| "Open original ↗" under the window | Open the source in a new tab |
| ⇣ button | Close the window and **stow it in the dock** (restorable, see [section 7](#7-the-dock-stowing-and-restoring)) |
| ✕ button / `Esc` | Close and **discard**. A video's sound stops too |
| Right-click (title or margin) | "Send to the dock" menu |

**Videos**: a video opened by clicking a card starts with sound. One opened by
the AI starts muted because of browser rules; press "🔊 Unmute". If the page has
never been clicked, autoplay itself is refused and a large **▶** appears over
the video. One click starts it with sound, and autoplay works from then on.

**Web pages**: pages that allow embedding open live, so you can scroll and
dismiss consent banners yourself. Pages that refuse embedding are shown as a
screenshot.

**Source line under a figure**: figures from documents show "Source: Authors.
Title. Venue, Year." copied from the document's first page. The AI gives the
same citation when asked.

## 7. The dock: stowing and restoring

The strip at the bottom ("Related") is the **dock**. Things that left the
current discussion and things you stowed sit there as chips and can always be
brought back. The AI does not forget what is in the dock: the map memory and the
stowed figures stay in its context.

**What goes there automatically**

- In network mode, concepts that drifted away from the focus (the center keeps
  about 12 nodes).
- In whiteboard modes, rows and headings that retired after going untouched
  (shown faintly for a while first).
- **Figures, tables and diagrams presented by the AI, once a minute or so has
  passed and the topic has moved on** (the same treatment as retired outline
  rows). Figures, videos and pages you opened yourself from a card are left
  alone; you may still be looking at them.
- The previous display when the right window is replaced by another one.

**Stowing by hand**

| Target | Action |
|---|---|
| A map node | Right-click → "Send to the dock" |
| An outline group box | Right-click → "Send this box to the dock" (the whole group) |
| A figure, table, video or page in the right window | The ⇣ button, or right-click the window → "Send to the dock" |

A node you stowed by hand does not return to the map automatically even when it
comes up again in conversation; stowing is read as "I don't need this on
screen".

**Reading the chips**

| Chip | Meaning |
|---|---|
| ● label | A parked concept. Dot color = type, brightness = importance (dimmer = further from the conversation) |
| Dashed border | Stowed by hand |
| 📌 | A pinned node that was parked because it became isolated (never disappears) |
| White / blue border | A concept you / the AI just mentioned (about to return to the center) |
| 🧩 title / 📊 title / 🖼 title / ▶ title / 🌐 title | A stowed diagram / table / figure / video / page (listed before the concept chips) |

**Restoring**

| Action | Effect |
|---|---|
| Click a concept chip | Return it to the center of the map (for chips stowed by hand) |
| Right-click a concept chip → "Return to the map" | Works for any chip, including ones parked automatically |
| Click a display chip (🧩 📊 🖼 ▶ 🌐) | Reopen it in the right window. A paged document resumes at the page it was stowed on |
| Right-click a display chip | "Reopen" / "Remove from the dock" |
| Say "bring back the earlier diagram", "show the table again" | The AI restores it from the dock (without redrawing) |

Dock chips can be **pointed at** too ("about this one down here…").

## 8. Reading the reference shelf (right column)

The right column is a **shelf of concrete examples** relevant to the discussion.
It is not a copy of the map's keywords: it holds **external examples not yet
mentioned** and **items verified by search**, so you can point and say "for
example, this one".

**Where cards come from**

- **Automatic related-work search.** Once a topic settles, related research,
  precedents and videos are searched in the background (10–20 s) and listed with
  source URLs. `--no-auto-related` turns this off.
- **Searches the AI runs** when you ask "look up …"; results go to the
  conversation and the shelf.
- **Loaded documents.** A dropped PDF becomes a card, and its figures are cut out
  and listed with 🖼 thumbnails (figures from the same document are grouped in a
  frame labeled with the document title).
- Examples the extractor picks from the conversation (rare; zero is normal).

**Reading a card**

| Display | Meaning |
|---|---|
| Icon | Kind: 📄 paper / ▶ video (real thumbnail) / 🖼 figure / 📎 document / 🔎 example / 📦 product / 👤 person / 🕐 event / ⚙️ technique / 📕 book |
| Square frame / round frame | Paper-like (paper, document, figure, book) / video |
| Blue "search" badge | Verified by web search (as opposed to an example from the conversation) |
| Title is a link | Has a source. Clicking opens it in place, not in a new tab |
| Topic headings | Cards are grouped by the topic under which they appeared |
| Faded | Older cards. They never disappear; scroll to revisit |
| Brief glow + scroll | **Just added** by a finished search or document load. A notice "A related video was found: '…'" also appears on the left |
| White frame | Your cursor is pointing at it |
| Blue frame | The AI is introducing it ("there is a related example, …, want to see it?") |
| Gold | Joint attention |
| Bright frame + wedge | This card is the one open in the right window (connected like a speech-bubble tail) |

**What you can do with a card**

- Click to open it in the right window ([section 6](#6-the-right-hand-window-figures-tables-videos-pages-and-zooming)).
- Hover and say "**read this paper**" or "**play this video**".
- "Read that paper" makes the AI fetch the PDF from the source URL and add it as
  a document (arXiv abstract pages are converted to the PDF automatically).
- URLs that failed to load stay on the shelf as cards with a failure note, so a
  pasted link never vanishes silently.

## 9. Left pane: summary, utterances, key points, background tasks

**Summary (top)**: minutes that grow as the conversation proceeds. Only new
developments, conclusions and agreements are added, one line each; nothing is
rewritten or deleted. Carried over by `--resume`.

**Utterances (bottom)**: finalized utterances as bubbles. **The AI is blue, you
are white.** While someone speaks a "growing bubble" streams in and is replaced
by the final one. While you talk a 🎤… "listening" bubble shows. Completed
searches and loads appear in the same list as centered, dashed **system
notices**. The two sections scroll independently.

**Current topic and key points (second column)**: not the transcript but the
points the extractor captured. When the AI is about to list "three things", the
items and heading appear **before it starts speaking**, and the first item lights
up the moment it says "first" (white = you, blue = the AI). Items can be pinned
by click and pointed at. In outline mode this column is folded into the map.

**Background tasks (bottom right of the left pane)**: search, related-work
search, document loading, file writing, deep reasoning, drawing and concept
extraction appear with **the model doing the work**, as a spinner → ✓ / ✕. The
conversation is never blocked, so keep talking.

## 10. Things you can ask for by voice

The AI uses its tools on its own during conversation, and reliably when asked.
Heavy work runs in the background and the result arrives later, so **keep
talking after you ask**.

| Say, for example | What happens |
|---|---|
| "Look up …", "Find related work on …" | Web search. Results reach the conversation in seconds and cards appear on the shelf |
| "Read that paper", "Load this URL" | The paper or page is fetched and added as a document; the AI gets a digest and figures appear on the shelf |
| "What does section 3 say about evaluation?", "What does Figure 1 show?" | The AI **re-reads the full text and page images** of a loaded document and answers with quotes |
| "Show Figure 1", "Show page 3" | The figure or page opens in the right window |
| "Explain it with a diagram", "Make a block diagram" | The AI draws a Mermaid diagram in the right window and explains while pointing at it |
| "Put that in a table", "Make a comparison table" | A table opens; its title and first column also become a box with items on the map |
| "Draw a timeline", "Make a layer diagram" | The background artist draws an SVG figure (tens of seconds; you are notified when it is done) |
| "Play that video" | Plays in the right window (the video you are pointing at has priority) |
| "Close the video", "Close the figure" | Closes the right window (the display stays in the dock) |
| "Bring back the earlier diagram", "Show the table again" | Restored from the dock to the right window |
| "Think hard about this", "Check this reasoning" | A stronger reasoning model works in the background; the answer arrives after tens of seconds to minutes while the conversation goes on |
| "Save this as a note", "**Save this as a report**", "Write the related-work section in LaTeX" | A document is composed from the conversation and **saved as a file in the session folder** (.md / .tex / .bib / .txt). A stronger model writes it; the AI does not read it aloud |
| "Extend the note.md from last time" | A new version built on the previous content is saved (the original is kept) |
| "List the saved files", "Which file is newest?" | Answered with names, timestamps and sizes |
| "Look at the screen" | The AI looks at an image of the screen (for spatial questions such as layout and size) |
| "This is important", "This angle matters" | The point gets pinned |
| (hovering) "Tell me more about this", "What do you think of this?" | Answers about the thing under the cursor |

Completion of "save as a report" is signaled by the chime (or voice), a notice
on the left and a ✓ at the bottom right. The file is in `sessions/<start time>/`.

## 11. Bringing in documents (drag and drop, paste)

Papers and other material can become **the subject of the discussion**. There
are three ways in.

| Method | Accepted |
|---|---|
| **Drop** anywhere on the screen | PDF / Word (.docx .doc .rtf .odt) / text / Markdown / HTML / images (PNG JPEG GIF WebP) |
| **Paste a URL** (⌘V) or drop a link | PDFs and web pages (http / https only; arXiv abstract pages become the PDF automatically) |
| **Paste text** or drop a selection | Text that is not a file (a passage from a paper, an email, notes). The first line becomes the title |
| `--document PATH_OR_URL` at start-up | The formats above except images; repeatable |

When a document loads (seconds to tens of seconds; "Loading document" shows at
the bottom left):

- Its digest, claims, structure, weak points and list of figures go to the AI,
  and the document's skeleton flows into the map **before you start talking**.
- **The document itself becomes a node** (beige rounded square) connected to the
  concepts drawn from it. It never fades when the topic moves on. Double-click
  opens the original.
- A card appears on the shelf, and for PDFs the **figures are cut out** into 🖼
  cards. Numbered figures are never dropped.
- **Images** are pasted into the conversation as they are, so you can point at
  "this part of the figure".
- Short documents (up to 6,000 characters) are pasted in full; PDFs of up to
  three pages also get their page images pasted.

Afterwards you can ask at any time "what does section 3 say?" or "what is the
y-axis of Figure 2?" and the AI **re-reads the full text and page images**. It
will not say "I only have a summary, please paste it again". Dropping the same
file again replaces the previous copy rather than adding a duplicate. With
several papers loaded, the AI keeps "Figure 1" of each paper apart.

Loaded documents are copied to `sessions/<start time>/docs/` and reloaded
automatically by `--resume`.

## 12. Ending, saving and resuming a session

**Ending**: the **End session** button at the right of the header (press twice
to confirm). The AI acknowledges, a summary is generated, the AI says a closing
line, and everything is saved. `Ctrl-C` also stops the program, but then no
summary or files are written.

**Saved to** `sessions/YYYYMMDD-HHMMSS/`

| File | Content |
|---|---|
| `summary.md` | Overview, points organized by issue, open questions, what to discuss next, ⭐ pinned points, references (with images for the ones you actually opened), the AI's diagrams (Mermaid) and tables |
| `transcript.md` | Every utterance with timestamps |
| `log.md` | Event log (utterances, gaze, joint attention, opened figures, searches, pins, dock…), appended during the session |
| `thoughtspace.json` | Map state and hand-over briefing for restoring |
| `docs/` | Copies of loaded documents |
| `media/` | Images of references you opened |
| others | Files written by "save this as a report" (.md / .tex / .bib …) |

**Resuming**:

```bash
python3 noemia.py --resume last                      # the most recent session
python3 noemia.py --resume sessions/20260729-195022  # a specific one
```

The map, summary, briefing, loaded documents and layout mode are carried over.
The AI also knows the files produced last time (summary.md, note.md …), so you
can ask "extend the note.md from last time". The closing screen shows the
resume command ready to paste.

## 13. Configuring theme.yaml

One file, `theme.yaml` at the repository root, holds both the **start-up
settings** (models, language, voices, reasoning effort) and the **look of the
screen** (fonts, colors, sizes). No code changes are needed.

**Rules**

- **Only the keys you write** override the defaults. Delete or comment out a line
  and that item returns to its default.
- **When changes apply**: screen settings on the next browser reload;
  `session:`, `models:` and `voices:` when the agent restarts.
- **Precedence**: command-line flag > theme.yaml > environment variable >
  built-in default.
- **The API key cannot go here.** It is read only from the environment variable
  `OPENAI_API_KEY`.
- Use another file with `--theme my-theme.yaml`.
- The shipped theme.yaml lists every key with a comment; where a value differs
  from the code default, the default is noted in parentheses.

**Main keys by section**

```yaml
session:                       # start-up (restart to apply)
  frontend: "realtime"         # voice frontend: realtime | live | webrtc
  model: "gpt-realtime-2"      # voice model for realtime
  reasoning_effort: "low"      # none | minimal | low | medium | high | xhigh
  lang: "ja"                   # ja | en
  announce_mode: "chime"       # sound for finished background work: voice | chime | none
  diagram_style: "mermaid"     # preferred diagrams: mermaid (instant) | svg (background artist)
  silence_prompt_sec: 12       # seconds of silence before the AI continues on its own (0 disables)

models:                        # background models (restart to apply)
  extract: "gpt-5.4-mini"      # concept extraction
  document: "gpt-5.4-mini"     # document digests and re-reading
  summary: "gpt-5.4-mini"      # end-of-session summary
  search: "gpt-5.4-mini"       # web search
  write: "gpt-5.4"             # file writing ("save as a report")
  reasoner: "gpt-5.4"          # background expert ("think hard")
  shadow: "gpt-5.4"            # shadow thinking layer (deep thought per utterance, with the screen)
  insight: "gpt-5.4"           # deep extraction (digs out underlying issues every few minutes)
  artist: "gpt-5.4"            # SVG artist (a stronger model gives better figures)
  live: "gpt-live-1"           # GPT-Live model (--frontend live / webrtc)

voices:                        # voices (restart to apply)
  agent: "cedar"               # the AI's voice (realtime). cedar = male, marin = female, …
  live: "marin"                # GPT-Live voice. Japanese: shida (male) / harema (female)
  announcer: "shimmer"         # voice for system notices (when Notify is set to voice)

header:                        # header toggles (all hidden by default)
  announce_switch: true        # "Notify"
  subtitle_switch: true        # "Subtitles"
  gaze_switch: true            # "Gaze" (debug)
  blackboard_switch: true      # "Blackboard" = a copy of the instructions sent to the AI (debug)
  nesting_switch: true         # "Nesting"
  meters_switch: true          # concept / relation / update / extraction meters

colors:
  accent: "#7cc4ff"            # accent (AI rings, links, buttons)
  foreground: "#e6edf3"        # text
  center_background: "#0f1726" # map background
  left_background: "..."       # left pane
  right_background: "..."      # right pane

key_points:   { font_size: 12.5, title_size: 15 }            # key-point list
transcript:   { font_size: 11.5, width: 250,                 # utterance bubbles and left column width
                agent_bubble: "...", user_bubble: "..." }    # bubble colors (AI / you)
subtitle:     { font_size: 14.5 }                            # subtitles
figure:       { left: 35 }                                   # left edge of the right window (vw); smaller = wider
references:   { title_size: 11.5, note_size: 10.5, thumb_size: 52, width: 200 }  # the shelf
outline:      { wrap: 24, box_background: "#ffffff", box_border: "..." }         # outline group boxes
tasks:        { font_size: 11 }                              # background task list
periphery:    { font_size: 11 }                              # dock chips
summary:      { font_size: 11.5 }                            # summary
clock:        { font_size: 12, color: "..." }                # elapsed-time clock
graph:
  animation_scale: 1           # layout animation speed (2 = twice as slow)
  central_max: 12              # network mode: max nodes in the center
  board_max: 20                # whiteboard modes: soft cap on nodes (0 = unlimited)
  periphery_max: 24            # max chips in the dock
  label_size: 11               # node label font size
  node_colors:                 # fill color per type
    topic: "#f5c542"
    question: "#ff9ecb"
```

(The block above shows the shape; the real file is nested the same way with a
comment on every line.)

**Common changes**

| Goal | Where |
|---|---|
| Use everything in English | `session.lang: "en"` (or `--lang en`) |
| Change the AI's voice | `voices.agent` (realtime) / `voices.live` (GPT-Live) |
| Silence the completion chime | `session.announce_mode: "none"` |
| Larger text (for projection) | `key_points.font_size` / `transcript.font_size` / `references.title_size` / `graph.label_size` / `subtitle.font_size` |
| A wider right window | Lower `figure.left` (for example 25) |
| Fewer nodes on the map | `graph.central_max` (network) / `graph.board_max` (whiteboard modes) |
| Better figures | A stronger model in `models.artist`, and `session.diagram_style: "svg"` |
| Deeper thinking | `session.reasoning_effort: "high"`, a stronger model in `models.reasoner` |
| Stop the AI from filling silences | `session.silence_prompt_sec: 0` |
| Show the debug toggles | `header.gaze_switch: true` / `header.blackboard_switch: true` |

## 14. When something goes wrong

| Symptom | Where to look |
|---|---|
| "This" resolves to the wrong thing | Dwell 0.35 s before speaking. Turn on "Gaze" and check what 👁 shows. A card the AI lit up is not your pointing |
| The figure in the right window is small | Wheel over it (⌘/Ctrl + wheel while paging). Permanently: lower `figure.left` |
| A node I stowed keeps coming back | Automatically parked nodes return when mentioned; stow it by hand with right-click and it stays put |
| I cannot find the dock | The strip at the very bottom. It always shows pinned or hand-stowed items |
| The map went off screen | The **Fit view** button, or re-enable auto fit |
| A video does not play | Press the large ▶ over the video (autoplay is refused until the page has been clicked once). No sound: press "🔊 Unmute" |
| The AI cannot answer about figures in a PDF | Is poppler installed (`brew install poppler`)? Did "Loading document" at the bottom left finish with ✓? |
| I cannot find the file from "save as a report" | In `sessions/<start time>/`. Completion shows as a notice on the left and a ✓ at the bottom right. You can ask "list the saved files" |
| Changed settings do not show | Screen settings need a browser reload; voices and models need an agent restart |
| The AI says it cannot do something | With `--frontend live` the AI cannot call tools. For screen and tools use `--frontend realtime` (the default) |

For start-up, API key and audio-device problems see the
[README troubleshooting section](../README.md#troubleshooting).
