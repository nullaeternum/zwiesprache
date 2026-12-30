# Guide for AI assistants

Zwiesprache is a German ⇄ English read-aloud reader for the Mac. Someone has probably asked you to install it, set it up or
change it. They may not be a programmer: explain in plain words, and do the work yourself where you can.

## Rules

- **Ask before a large download**, and say how large it is: Apple's command line tools (several GB on disk), Ollama, and
  every AI model (3 GB and more).
- **Never ask for, read, type or store an API key or a password.** The person types a key into the app themselves: Settings ▸
  Translation. Do not open `ai-keys.json`.
- **AI, phone access and Tailscale are off by default.** Switch one on only if the person chose it. Say where their text would
  go (see *Privacy and safety* in README.md) and that an API key costs money.
- **The library is theirs:** `~/Library/Application Support/Zwiesprache`. Do not delete or move anything in it, and do not
  put their books, words or translations anywhere else, including a commit.
- Never open port 47800 to the internet: no router port forwarding and no Tailscale Funnel.
- No `sudo` is needed for any step.

## Install

1. Check the Mac. It needs Apple silicon and macOS 13 or later.

   ```bash
   uname -m; sw_vers -productVersion; xcrun --find swiftc; command -v uv
   ```

   - No `swiftc`: the person runs `xcode-select --install` and confirms in the window that opens.
   - No `uv`: `brew install uv`, or the installer from https://docs.astral.sh/uv/ if they have no Homebrew.
2. Build and install. It takes a few minutes. The Python libraries need about 120 MB.

   ```bash
   ./build.sh
   ```

   It quits a running Zwiesprache and replaces the app in Applications (`~/Applications` if that is not writable). It keeps
   the library. `./build.sh --no-install` only builds, into `build/`.
3. Open it and check that it runs:

   ```bash
   open -a Zwiesprache; sleep 5; pgrep -x Zwiesprache && tail -5 ~/Library/Application\ Support/Zwiesprache/logs/*
   ```

4. The person drags an EPUB or PDF onto the window.

## Choices to offer

Ask what they want, one thing at a time. "None of it" is a good answer: the app works without AI and without a phone.

**1. English while reading.** Settings ▸ Translation ▸ *Translate the page I am reading*.

- *Ollama* is private and free, but needs a download and enough memory. Check with `sysctl -n hw.memsize`: with 8 GB, suggest
  a service with an API key instead, or a single 4b model; with 16 GB, the 4b models; with 32 GB or more, a 12b model.
  - Install Ollama from https://ollama.com, or with `brew install --cask ollama-app`, and open it.
  - `ollama pull translategemma:4b` (3.3 GB) for pages. `ollama pull gemma3:4b` (3.4 GB) for words.
  - One model for both: `gemma3:4b` in both fields. TranslateGemma cannot explain words.
- *Claude* or *ChatGPT*: the person makes an API key on platform.claude.com or platform.openai.com and types it into Settings.
  This is billed per use, separately from a Claude or ChatGPT subscription.
- *Try it* in Settings translates one sentence. Have them press it, and use its message to fix problems.

**2. Explaining words.** *Explain the German words I press*, below that. Without it, a press just saves the word.

**3. iPhone or iPad at home.** Settings ▸ iPhone and iPad. They scan the QR code on the same Wi-Fi, then Share ▸ Add to Home
Screen. If macOS asks about incoming connections for Python, they choose Allow.

**4. Away from home.** They install Tailscale (https://tailscale.com) on both devices and sign in to the same account
themselves. Then they switch on *Also away from home, with Tailscale* and scan the new code.

**5. Voices, speed, text size, level.** All in Settings. From Terminal, with the app closed:

```bash
python3 tools/settings.py
```

```bash
python3 tools/settings.py fontSize 22
```

It checks every value. It does not change phone access (that needs the QR code in the app) and it knows nothing about API keys.

## Translating a whole book yourself

If they ask you to translate a book, you can write the English and add it with `tools/translations.py`: run it with `--help`,
export a chapter, add `"en"` to each line, import it. Work chapter by chapter and keep names and tone consistent. It is a lot
of text: say so first. Existing English is kept unless they ask you to replace it.

## Reading a scan better than the app does

The app reads scans with Apple's text recognition: good for clear modern print, poor for Fraktur and bad scans. If they ask you
for a better version, look at the pages yourself and make an EPUB.

1. **First** look for a ready EPUB (Project Gutenberg, German Wikisource). If there is none, say that the pictures of the pages go
   to the company that runs you and that a whole book uses a lot of allowance or credit. Ask whether they may copy this book. Do
   one chapter, show it to them, and go on only if they are happy with it.
2. **Make a picture of each page**, in a folder outside this project:

   ```bash
   "$HOME/Library/Application Support/Zwiesprache/venv/bin/python" -c 'import pathlib, pymupdf, sys; out = pathlib.Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True); [p.get_pixmap(dpi=200).save(out / f"{n:04}.png") for n, p in enumerate(pymupdf.open(sys.argv[1]), 1)]' "/path/to/scan.pdf" "$HOME/scan-pages"
   ```

3. **Share out the pages** if you can run several agents: 10 to 20 pages each, a few agents at a time. Each writes one text file per
   page (`0001.txt`) and gets these rules:
   - Write down exactly what is printed. Keep the old spelling. Do not correct, modernise, shorten, translate or fill in from memory.
   - Enlarge a doubtful place first. Mark what still cannot be read as `[?]` instead of guessing.
   - Leave out page numbers and running headers. One empty line between paragraphs. Start a chapter title with `# ` and a footnote
     with `[note] `.
   - Join words divided at the end of a line. If the last paragraph goes on over the page, end the file with `[goes on]`; keep the
     hyphen of a word divided there.
   - Fraktur: ſ is s, ⸗ is a hyphen, and these are easily confused: ſ/f, A/U, B/V, K/R, N/R, S/E/G, T/L/C, k/t, x/r.
4. **Put it together and check it.** No page missing or twice; paragraphs and words joined across pages; footnotes out of the
   running text. Compare some pages from the beginning, middle and end with their pictures, and every `[?]`. Tell the person what
   stayed unclear.
5. **Make the EPUB:** one XHTML file per chapter, its title in `<h1>`, each paragraph in `<p>`, language `de`, with title
   (`dc:title`) and author (`dc:creator`). `epub()` in `tests/sample.py` writes the smallest one the app accepts. Save it next to
   the scan; the person drags it onto the window. Do not make a PDF: a hidden text layer in a scanned PDF is often ignored.
6. When they are happy with the book, offer to delete the folder with the pictures and text files.

The new book starts without the reading position and the translations of the old one. Words they saved stay.

## When something does not work

- **Logs:** `~/Library/Application Support/Zwiesprache/logs/`.
- **The build stops at "Compiling":** update the command line tools (System Settings ▸ General ▸ Software Update).
- **The build stops at the Python environment:** delete only the `venv` folder in the library folder and build again.
- **No voice:** reading aloud needs the internet. `edge-tts` is unofficial and sometimes needs an update; building again gets
  the newest version only after that `venv` folder is deleted.
- **A phone cannot connect:** same Wi-Fi? Zwiesprache open and the Mac awake? Firewall allowing Python (System Settings ▸
  Network ▸ Firewall)? Then try the second address under the QR code.
- **Tailscale is not found:** both devices must show as connected in the Tailscale app.

## Changing the code

| Where | What |
|---|---|
| `run_backend.py`, `backend/server.py` | the engine: a local web server on port 47800, its routes and who may use them |
| `backend/importer.py`, `mac/ocr.swift` | reading EPUB and PDF, and scans with Apple's Vision |
| `backend/translator.py` | Ollama, Claude and OpenAI; the queue that translates the page being read; API keys |
| `backend/explain.py` | what a pressed word means: instructions and the shape of the answer |
| `backend/tts.py`, `backend/lexicon.py`, `backend/backup.py` | voices; word forms, levels and revision; daily backups |
| `backend/db.py` | the SQLite library, and every setting with its default and allowed values |
| `web/` | the reader: plain HTML, CSS and JavaScript, no build step |
| `mac/main.swift` | the Mac window around it |

- Keep it this simple: no framework, no build step for the page.
- Keep these promises: existing English is never overwritten without asking; only what the reader is on is sent to an AI
  service; an API key never appears in the library, a backup, a log or an answer to a page; a phone cannot change AI or
  phone settings.
- Settings ▸ Translation ▸ *Model* takes any model name, so a newer model needs no code change.
- Tests: `./test.sh`, or some of them: `./test.sh tests.test_translate`. They need the environment that `build.sh` makes (or
  another Python with `requirements.txt`, named in `ZW_PYTHON`) and Google Chrome for the reader. `tests/services.py` plays
  the three AI services: never call a real one from a test. Every test uses made-up text; keep real books out.
