# Zwiesprache: read in two tongues

A German ⇄ English reader for the Mac that reads your books aloud, paragraph by paragraph, in both languages.
You bring your own EPUB and PDF books. A personal project, shared as it is.

![A page of the reader: each German paragraph with its English below](docs/reader.png)

- **Your books.** Import EPUB or PDF: drag them onto the window or press ⌘O. Scanned PDFs are read with the text
  recognition built into macOS, on your Mac. It is good, not perfect: see [Scanned books](#scanned-books).
- **Read aloud** in both languages with natural voices. The sentence being spoken is lit and the spoken word gets a box.
  Speed, voices, order and pauses are yours to set.
- **English while you read (optional).** Let a local AI model, Claude or ChatGPT translate the page you are on.
- **Press a word** to save it for revision with flashcards. With AI switched on, a press can also explain the word: its
  meaning in that sentence, its grammar, forms, common phrases and examples.
- **Words above your level** are underlined, and each book shows how much of its vocabulary you know.
- **iPhone and iPad.** Read the same books in Safari at home, or anywhere with Tailscale. Nothing is installed from a store.
- **Two looks:** *Cathedral* (dark) and *Mist* (light), with the languages interleaved or side by side.

## What you need

- A Mac with Apple silicon (M1 or later) and macOS 13 or later
- Apple's command line tools: `xcode-select --install`
- [uv](https://docs.astral.sh/uv/), which sets up Python for the app: `brew install uv`
- An internet connection for reading aloud

There is no ready-made download: you build the app on your own Mac, which takes a few minutes.

## Install

### Let an AI assistant do it

Open this folder with Claude Code, Codex or another assistant that can run commands, and say:

> Read AGENTS.md, then install Zwiesprache on this Mac and help me choose the settings.

[AGENTS.md](AGENTS.md) tells it what to run, what to ask you first, and what to leave to you.

### Or do it yourself

```bash
./build.sh
```

This sets up the Python engine, builds the app and puts it into Applications. Run it again after changing or updating
the code. Your library is kept.

## Scanned books

An EPUB, or a PDF with real text, is always better than a scan. For a scan, the app uses Apple's text recognition, set to
German and English. It is free and private, but it makes mistakes:

- **Clear modern print** usually comes out well, with a wrong letter here and there.
- **Fraktur, the old German type, comes out badly.** On a test page more than one word in four was wrong: *Tauben* became
  *Sauben*.
- **Blurred, crooked or dark pages, handwriting, notes in the margin, footnotes and tables** can come out wrong or in the
  wrong order.
- On macOS 26 or later, built with Xcode 26 tools or later, it also understands the layout of a page. Older Macs read line by
  line. If some pages could not be read, the app says which ones.

Look through a few pages before you start a long book. If there are too many mistakes:

1. **Look for a ready EPUB.** Many old German books are free at [Project Gutenberg](https://www.gutenberg.org) and
   [German Wikisource](https://de.wikisource.org).
2. **Let an AI assistant read the pages.** Claude Code, Codex and others can look at the pictures of the pages and write down
   the text, often much better than ordinary text recognition. Open this folder with one and say:

   > Read AGENTS.md, then make an EPUB from my scan at (where the file is). Split the pages among several agents.

   The pictures of the pages go to the company behind the assistant, and a whole book uses a lot of your allowance or credit, so
   try one chapter first. An assistant can misread or skip things too, and may decline to copy a book that is still in
   copyright. Do this only with books you have the right to copy.
3. **Use another OCR program**, one with a Fraktur mode for old books. Save its result as **EPUB, not PDF**: in a scanned PDF
   the app often ignores the hidden text of other programs and reads the pictures again itself.

Then import the EPUB as a new book.

## English translations

A book starts with German only. There are two ways to add English, and English that is already there is never replaced.

**While you read.** Settings ▸ Translation ▸ *Translate the page I am reading*. It is off until you choose a service:

| Service | What you need | Where the text goes |
|---|---|---|
| Ollama | [Ollama](https://ollama.com) and a model on your Mac | nowhere: it stays on your Mac, unless you enter another computer's address |
| Claude | an API key from [platform.claude.com](https://platform.claude.com) | to Anthropic |
| ChatGPT | an API key from [platform.openai.com](https://platform.openai.com) | to OpenAI |

Only the page you are on and the next one are translated, and every result is kept in your library, so nothing is
translated or paid for twice. An API key is billed separately from a Claude or ChatGPT subscription. *Try it* in Settings
translates one sentence, so you can see whether it works.

For Ollama, get one model for pages and one for words:

```bash
ollama pull translategemma:4b
```

```bash
ollama pull gemma3:4b
```

Each is a download of about 3.4 GB. TranslateGemma only translates, so it cannot explain words. To save space, use
`gemma3:4b` for both. The larger versions (`12b`, about 8 GB, and `27b`, 17 GB) need a Mac with more memory.

**A whole book at once.** Ask an AI assistant working in this folder to translate a book for you, or write the English
yourself:

```bash
python3 tools/translations.py list                          # every book: how much has English
python3 tools/translations.py status "effi briest"          # chapter by chapter
python3 tools/translations.py export "effi briest" --chapter 2 -o ch2.jsonl
python3 tools/translations.py import "effi briest" ch2.en.jsonl --model claude-opus-5-6
```

`export` writes one line for each paragraph without English: `{"ch": 2, "i": 7, "k": "p", "de": "…"}`. Add `"en": "…"` to
each line and `import` the file. The German is checked against the book, so a misaligned file stops before anything is
written.

## Words

Press a word to save it, with its sentence, to your word hoard. There you can search your words and revise them as
flashcards.

To have words explained, choose a service as above and switch on *Explain the German words I press*. A press then opens a
card with the meaning in that sentence, grammar, forms, common phrases and examples, and a button to save the word. Saved
words keep their notes. AI makes mistakes, small local models more than large ones.

## On the iPhone and iPad

1. On the Mac: Settings ▸ iPhone and iPad ▸ *Read on my iPhone and iPad*. A QR code appears.
2. On the iPhone or iPad, on the same Wi-Fi: point the Camera at the code and tap the link. It opens in Safari.
3. Share ▸ **Add to Home Screen**. From then on it opens like an app, with the same books, words and reading position.

The Mac must be awake with Zwiesprache open. While the switch is on, it stays awake when plugged in; closing the lid still
puts it to sleep. If the Mac asks whether *Python* may accept incoming connections, choose Allow: that is Zwiesprache's
engine.

**Away from home.** Install [Tailscale](https://tailscale.com) on the Mac and on the iPhone or iPad, and sign in to the
same account on both. Then switch on *Also away from home, with Tailscale* and scan the new code. Tailscale connects your
own devices privately and encrypts the connection.

## Privacy and safety

- Your books, words and translations stay on your Mac, in `~/Library/Application Support/Zwiesprache`.
- **Reading aloud sends the text being read to Microsoft**, whose online Edge voices speak it. This uses the unofficial
  [edge-tts](https://github.com/rany2/edge-tts) library, so it could stop working one day.
- **Claude or ChatGPT**, if you choose one, gets the page you read, the paragraph before it, and the words you ask about.
  How long they keep it is up to their terms; Anthropic keeps what is sent to Claude Opus 5.6, the default, for 30 days.
- For Claude Opus and Sonnet, the app lets Anthropic pass a text that one model declines on to another Claude model.
- API keys are kept in a file that only your Mac account can read. They are never shown again, and never in backups or logs.
- The door for phones is closed until you open it. Then it lets in only devices on the same network (and, if you switch it
  on, through Tailscale), and only with the pairing code. *New code* unpairs all of them.
- On Wi-Fi the connection to a phone is not encrypted, so switch it off on public Wi-Fi. Never open port 47800 to the
  internet in your router or with Tailscale Funnel.

## Keys

| Key | |
|---|---|
| Space | play / pause |
| ← → | previous / next page (scrolls a long page first) |
| ↑ ↓ | previous / next paragraph |
| click a word | save it, or explain it |
| click beside the text / double-click a paragraph | set your place / read from here |
| W | word hoard (in revision: Space reveals, 1–4 grade) |
| B | bookmark this page (again to remove) |
| L | interleaved ⇄ side by side |
| T | show / hide translation |
| C | chapters |
| + / − | text size |
| Esc | back to library |
| ⌘P, ⌘], ⌘[ | play/pause, next/previous paragraph |
| ⌘, | settings |

## Good to know

- **Older systems.** The underlines and the box around the spoken word need Safari 17.2 or iOS 17.2. If they are missing,
  install the latest Safari or iOS update. Everything else works without them.
- **Backups.** One a day while the app is open, the last fourteen kept, in `backups/` in the folder above. To restore one,
  quit the app, unzip it and copy `library.db` and `books` back, deleting `library.db-wal` and `library.db-shm` first.
- **Settings from Terminal:** `python3 tools/settings.py` lists them all, with the app closed.
- **Remove the app:** delete it from Applications. Your library is in the folder above; delete that too if you want it gone.
- **What was tested.** The three AI services are tested with stand-ins, not with the real ones, and Tailscale with made-up
  addresses. If something does not work with yours, please open an issue.

## For developers

```bash
./test.sh
```

This runs the engine and the reader (in a hidden Google Chrome) with a throwaway library, never yours, and calls no paid
service. [AGENTS.md](AGENTS.md) says where things are.

## Licence and credits

Zwiesprache is free software under the [GNU Affero General Public License, version 3](LICENSE). It comes without any
warranty. The books you import are yours to have the rights to; none are included.

It includes:

- Word forms and meanings in `data/dict_de.sqlite`, made with `tools/build_dict.py` from the German entries of
  [Wiktionary](https://en.wiktionary.org), extracted by [kaikki.org](https://kaikki.org):
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- Word frequencies in `data/freq_*.txt` from [FrequencyWords](https://github.com/hermitdave/FrequencyWords) by Hermit Dave,
  based on OpenSubtitles 2018: [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- The fonts Cinzel, EB Garamond and UnifrakturMaguntia: SIL Open Font License 1.1, texts in `web/fonts/`

`build.sh` installs these libraries on your Mac: PyMuPDF (AGPL-3.0), edge-tts (LGPL-3.0), aiohttp (Apache-2.0 and MIT),
lxml and qrcode (BSD), and Anthropic's library for Claude (Apache-2.0), with what they need in turn.

Zwiesprache is not connected to Apple, Microsoft, Anthropic, OpenAI, Ollama or Tailscale.
