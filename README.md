# Noemia — a shared thought space for human–AI voice dialogue

**English** | [日本語](README.ja.md) | Project page: <https://lab.rekimoto.org/projects/noemia/>

Noemia is a research prototype that lets you talk with an AI by voice while a
**concept map of the conversation grows on screen in real time**. Topics,
sub-topics, questions, assumptions and their relations appear as nodes while you
speak, grow when they are revisited, and fade when the discussion moves on.
The AI sees the same screen you do: it knows what the map shows, what you are
pointing at with the cursor, which reference cards are on the shelf, and which
figure is open. Pointing at something and saying "this one" simply works.

The voice loop runs on the OpenAI Realtime API. Everything else, such as concept
extraction, web search, document reading, deep reasoning and figure drawing,
runs as background workers on the Responses API so the voice never waits.

![Noemia screen: (A) conversation transcript, (B) itemized discussion points on the concept map, (C) related information on the shelf, (D) an opened reference in the right window](docs/noemia.png)

## Demo video

[![Noemia demo video](https://img.youtube.com/vi/pYJF0-ldjwA/maxresdefault.jpg)](https://www.youtube.com/watch?v=pYJF0-ldjwA)

<https://www.youtube.com/watch?v=pYJF0-ldjwA>

## What it does

- **Live concept map.** Every few seconds a structured extraction of the
  conversation updates the map with small diffs. Nodes are merged
  deterministically, decay when unmentioned, and pinned nodes never disappear.
  Five layouts: network, mind map, rightward, clusters and outline.
- **Shared gaze.** Hovering a node, bullet or reference card for a third of a
  second tells the AI what you are pointing at. "This point", "that video" and
  "the earlier one" resolve to the thing under your cursor.
- **Key points before they are spoken.** When the AI is about to list items it
  first posts the list, then speaks; the item being spoken lights up.
- **References shelf.** Related papers, demos and videos are searched in the
  background and shown as cards. Click a card to open the paper page, figure or
  video in the right-hand window. Drop a PDF, a URL or a text snippet onto the
  screen and it becomes a document the AI can quote from, including figures.
- **Figures, tables and diagrams.** The AI draws Mermaid diagrams, tables and
  SVG figures to explain, and can show a specific figure or page of a document.
  Displays that are no longer relevant move to the dock at the bottom and can be
  brought back with a click.
- **Background experts.** "Think hard about this" hands the question to a
  stronger reasoning model without blocking the conversation. "Save this as a
  note / LaTeX" writes a file into the session folder.
- **Session record.** Ending a session produces a Markdown summary, a full
  transcript, an event log and a restorable map state. `--resume last`
  continues where you left off.
- **Japanese and English.** `--lang en` switches the voice, extraction, screen
  labels and prompts to English.

## Requirements

- **macOS** (tested) with a microphone and speakers. Headphones are strongly
  recommended to avoid the AI hearing itself. Linux should work for the core
  loop but is untested; Word-document import uses the macOS `textutil`.
- **Python 3.10 or newer** (developed on 3.13).
- An **OpenAI API key on a paid account with credit**. The Realtime API is not
  available on the free tier (you will see a WebSocket close code 1013 /
  `insufficient_quota`).
- A browser: **Google Chrome is recommended** (the development and testing
  environment is macOS + Chrome). No Node.js or build step: the UI is static and
  the JavaScript libraries are bundled under `web/vendor/`.
- Optional, for reading PDF documents: **poppler** (`pdftotext` and
  `pdftoppm`). Without it PDFs cannot be read; everything else still works.

### Platform and browser notes

| Item | Status |
|---|---|
| macOS + Chrome | The tested configuration. Everything described in this README and the manual works here |
| Safari / Firefox / Edge | The UI should work (recent versions: the CSS uses `:has()` and `backdrop-filter`), but it is not routinely tested. Video autoplay rules differ between browsers |
| Linux | The core loop (Python audio via PortAudio, Realtime API, browser UI) should work but is untested. Word-document import (`textutil`) and posting to Zoom chat (`osascript`) are macOS-only |
| Windows | Untested. No Windows-specific code paths exist, but PortAudio device handling and the headless-Chrome lookup have not been verified |
| Screenshots of web pages and of the UI (`look_at_screen`, previews of non-embeddable pages) | Need **Google Chrome or Chromium installed** on the machine running `noemia.py` (looked up on `PATH` and at `/Applications/Google Chrome.app`). Without it these features are skipped; nothing else breaks |
| `--frontend webrtc` | Audio runs in the browser via WebRTC, so the page must be opened in a browser that supports `getUserMedia` (Chrome recommended) and from a **secure context**: `http://127.0.0.1:8765` / `localhost` is fine, but opening it over plain HTTP from another machine will be refused by the browser |
| Microphone permission | macOS asks once for microphone access for the terminal app (Terminal, iTerm, VS Code…) running `noemia.py`. With `--frontend webrtc` the browser asks instead |
| Screen size | Designed for a laptop or external display of about 1,400 px width or more with the window maximized. On narrow windows the left pane, map and shelf become cramped; there is no mobile layout |
| Audio devices | Internal microphone + speakers cause the AI to hear itself; use headphones, or `--echo-cancel half` / `aec`. Device lists are read once at start-up, so plug in headsets before launching |
| Network | Outbound HTTPS/WSS to `api.openai.com` only. The UI server listens on `127.0.0.1` by default; `--ui-host 0.0.0.0` exposes it on the LAN without authentication, so do that only on a trusted network |

## Installation

```bash
git clone https://github.com/rkmt/noemia.git
cd noemia
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# optional: PDF support (text and page images for figures)
brew install poppler
# optional: nicer HTML extraction when you drop a web page
pip install beautifulsoup4
```

The Python dependencies are just `sounddevice`, `websockets`, `aiohttp` and
`numpy`.

## Setting your OpenAI API key

Noemia reads the key from the environment variable **`OPENAI_API_KEY`** and
exits with `OPENAI_API_KEY is not set.` if it is missing. The key is the only
secret; it is never written to `theme.yaml` or any file in this repository.

Pick one of the following.

**Option 1: export it in the current shell (temporary)**

```bash
export OPENAI_API_KEY='sk-...'
python3 noemia.py
```

**Option 2: a `.env` file (recommended for daily use)**

```bash
cp .env.example .env
# open .env and replace sk-... with your real key
```

Noemia does **not** load `.env` automatically (it does not depend on
`python-dotenv`), so source it before running:

```bash
set -a; source .env; set +a
python3 noemia.py
```

`.env` is listed in `.gitignore`, so it will not be committed.

**Option 3: your shell profile (permanent)**

```bash
echo "export OPENAI_API_KEY='sk-...'" >> ~/.zshrc
source ~/.zshrc
```

To check that the key works:

```bash
curl https://api.openai.com/v1/models -H "Authorization: Bearer $OPENAI_API_KEY" | head -c 300
```

All other settings (models, language, voice, reasoning effort) can be written in
`theme.yaml` instead of environment variables; see
[Configuration](#configuration).

## Running

```bash
python3 noemia.py
```

This starts the voice session and the visualization server and opens your
browser at `http://127.0.0.1:8765/`. Just start talking: turn-taking is handled
by server-side voice activity detection, and you can interrupt the AI at any
time by speaking. Stop with `Ctrl-C`, or click **End session** in the header to
get a summary and save the session.

Common variations:

```bash
python3 noemia.py --lang en                 # everything in English
python3 noemia.py --voice marin             # another voice for the AI
python3 noemia.py --document paper.pdf      # start with a document already loaded
python3 noemia.py --resume last             # continue the most recent session
python3 noemia.py --no-ui                   # voice only, no browser
python3 noemia.py --echo-cancel half        # built-in mic + speakers without headphones
```

### Voice frontends (`--frontend`)

| Value | Backend | When to use |
|---|---|---|
| `realtime` (default) | `gpt-realtime-2` via the Realtime API | Working with the screen and tools. The AI itself can call search, document reading, figure display, diagrams, tables, file writing and the background reasoner, and can receive screenshots and PDF pages. |
| `live` | GPT-Live (`v1/live/sessions`), audio handled by Python | Most natural turn-taking, Japanese voices (`shida`, `harema`). The model cannot call tools; a few requests ("play", "close", "draw", "save as a report") are detected from your wording and routed to the background workers. |
| `webrtc` | GPT-Live with audio in the browser | Server/browser setups where the Python process has no audio device. Echo is handled by the browser. |

```bash
python3 noemia.py --frontend live --live-voice shida
```

## Using the screen

The full **[User Manual](docs/MANUAL.md)** covers every part of the screen:
talking, pointing with the cursor, pinning, scrolling and zooming the map, the
right-hand window and its zoom, stowing things in the dock and restoring them,
reading the reference shelf, voice commands, bringing in documents, and
`theme.yaml`. The essentials:

Once the browser opens, **just speak**. The AI stops immediately when you start
talking; it never interrupts you.

**Header, left to right**

| Item | Meaning |
|---|---|
| Topic | The current center of the discussion (the yellow node) |
| 👁 | What your cursor is pointing at, as sent to the AI |
| Reasoning low / mid / high | Thinking depth of the voice model; higher is smarter and slower to start |
| 🎤 | Mute your microphone. The AI is told you are muted so it does not ask "are you there?" |
| ⏸ | Pause the AI's voice. Subtitles and the map pause with it and resume from where they stopped; speaking un-pauses |
| Layout / Auto fit / Fit view | Map layout (network, mind map, rightward, clusters, outline) and viewport controls |
| 0:00 | Elapsed time |
| End session | Summarize, save and quit (click twice to confirm) |

**Mouse and keyboard**

| Action | Effect |
|---|---|
| Hover a node, bullet or card for 0.35 s | Counts as pointing; "this" now refers to it |
| Click a node or bullet | Toggle a 📌 pin (the item never decays and is always included in summaries) |
| Double-click a node with a URL | Open the source |
| Click a reference card | Play the video / open the page or figure in the right window |
| Right-click a node or group box | Send it to the dock at the bottom; click a dock chip to bring it back |
| ⇣ on the right window | Send the open figure / table / video to the dock. ✕ or `Esc` closes it instead |
| Drop or paste a file, URL or text | Load it as a document |
| `+` / `-`, arrow keys | Zoom and pan the map |

**Things you can ask**

| Say | What happens |
|---|---|
| "Look up …" | A web search runs in the background; results arrive in the conversation and on the shelf |
| "Read that paper" | The paper on the shelf is downloaded and read in full |
| "Show Figure 1" / "Show page 3" | The figure or page appears in the right window |
| "Make a diagram" / "Put that in a table" | The AI draws a Mermaid diagram or table |
| "Play that video" | Plays in the window (the one you are pointing at has priority) |
| "Close the video" / "Bring back the earlier diagram" | Closes the window / restores a docked display |
| "Think hard about this" | A stronger reasoning model works on it in the background |
| "Save this as a note" / "Write the related work in LaTeX" | A file is written into the session folder |

**When a session ends**, `sessions/<timestamp>/` contains `summary.md`
(summary, pinned points, references actually viewed, AI diagrams and tables),
`transcript.md`, `log.md`, `thoughtspace.json` (for `--resume`) and any files
the AI wrote for you.

## Configuration

`theme.yaml` holds both the startup settings and the look of the screen. Only
the keys present override the defaults, and the file is commented in English.

- `session:` frontend, voice model, reasoning effort, language, notification
  sound, preferred diagram style, silence handling.
- `models:` which model runs each background worker (extraction, documents,
  summary, search, file writing, deep reasoning, shadow thinking, figure
  drawing).
- `voices:` the AI's voice for each frontend and the announcer voice.
- `header:`, `colors:`, `key_points:`, `transcript:`, `references:`, `graph:`
  and so on: fonts, sizes and colors of each pane.

Precedence is **command-line flag > `theme.yaml` > environment variable >
built-in default**. Screen settings apply on the next browser reload; session,
model and voice settings apply when the agent restarts. Use `--theme other.yaml`
to switch files.

Run `python3 noemia.py --help` for the full list of options. The ones most people
touch:

| Option | Default | Meaning |
|---|---|---|
| `--lang` | `ja` | `en` switches the whole system to English |
| `--frontend` | `realtime` | `realtime` / `live` / `webrtc` (see above) |
| `--model` | `gpt-realtime-2` | Voice model for the realtime frontend |
| `--voice` | `cedar` | Voice for the realtime frontend |
| `--reasoning-effort` | `low` | Initial thinking depth; changeable in the header |
| `--document PATH_OR_URL` | — | Preload documents (repeatable) |
| `--resume last` | — | Continue the most recent saved session |
| `--extract-model` | `gpt-5.4-mini` | Model for concept extraction |
| `--no-search` / `--no-auto-related` | — | Disable web search / only the automatic related-work search |
| `--echo-cancel` | `off` | `half` (mic closed while the AI speaks) or `aec` (needs `speexdsp`) for speaker setups |
| `--ui-port` | `8765` | Port of the visualization server |
| `--sessions` | `./sessions` | Where sessions are saved |

## Troubleshooting

- **The WebSocket closes with 1013 / `insufficient_quota`.** The account has no
  credit or is on the free tier. The Realtime API needs a paid account.
- **`OPENAI_API_KEY is not set.`** Export the key in the same shell you run
  from, or `set -a; source .env; set +a` first.
- **The audio stutters when using the built-in microphone and speakers.** Use
  headphones, or run with `--echo-cancel half`.
- **PDFs cannot be read / "I cannot see the figure".** Install poppler
  (`brew install poppler`); `pdftoppm` is what produces the page images the AI
  reads figures from.
- **The AI does not search.** Check that you did not start with `--no-search`,
  and that the account has access to the hosted `web_search` tool on the
  Responses API.
- **Nothing changes on screen after an update.** Reload the browser page; the
  server disables caching but an old tab may still be connected.
- **Ctrl-C does not quit.** Press it a second time for an immediate exit.

## Project layout

```
noemia.py          voice agent and all bridges (audio, search, documents, writer, reasoner, artist, session control)
live_frontend.py   GPT-Live frontend (--frontend live / webrtc)
orbital2.py        optional Orbital2 dial/joystick input
thoughtspace/      concept graph, extractor, engine, web server, search, documents, session archive
web/               browser UI (static; libraries bundled under vendor/)
prompt_ja.txt      personality and speaking rules of the voice agent (Japanese)
prompt_en.txt      same, English (used with --lang en)
theme.yaml         startup settings and screen theme
requirements.txt   Python dependencies
docs/              user manual (MANUAL.md / MANUAL.ja.md)
test_*.py, test_*.js, verify_*   tests and verification harnesses (see below)
replay_session.py  replays a session recorded with --record in the browser (no API needed)
replay_demo.py     feeds a scripted conversation to the visualization (no microphone needed)
```

## Development and tests

None of the tests needs a microphone; only the ones marked use the API.

```bash
python3 test_graph.py        # concept graph: merging, decay, pins, key points
python3 test_engine.py       # timing: when things reach the screen, speech pacing, bridges
python3 test_documents.py    # document loading, figures, show_figure / consult contracts
python3 test_live_shim.py    # GPT-Live translation shim
python3 test_orbital2.py     # Orbital2 packet parsing
node test_mindmap.js         # whiteboard layouts (mind map, rightward, clusters, outline)
node verify_layout.js --latest 8                                  # layout quality on saved sessions
node verify_motion.js testdata/motion-fixture.jsonl --hold=5 --check   # on-screen motion regression gate
python3 verify_graph.py sessions/<dir> --rebuild                  # rebuild a graph from a transcript (uses the API)
python3 replay_demo.py --speed 3 --no-browser                     # scripted conversation (uses the API)
```

## Citation

Project page: <https://lab.rekimoto.org/projects/noemia/>

If you use Noemia in your research, please cite:

```bibtex
@inproceedings{Rekimoto2027Noemia,
  author    = {Jun Rekimoto},
  title     = {Noemia: A Shared Thought Space for Asymmetric Multimodal Grounding in Human--AI Voice Dialogue},
  booktitle = {Proceedings of the 2027 CHI Conference on Human Factors in Computing Systems},
  series    = {CHI '27},
  year      = {2027},
  month     = may,
  publisher = {ACM},
  address   = {New York, NY, USA},
  location  = {Pittsburgh, PA, USA}
}
```

Preprint: <https://arxiv.org/abs/2612.49550>

## License

See [LICENSE](LICENSE).
