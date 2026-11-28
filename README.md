# morph

**Convert, merge and transform files from one hotkey.** Documents, PDFs, images,
audio and video, in a keyboard-driven picker (rofi or fzf) with vim keys,
zoxide-style file finding and clipboard input/output.

Quality comes first. morph is lossless wherever the formats allow it, and it
**checks every result** before it says ✓. It compares pixels, compares the
embedded bytes, counts pages, measures how much text survived, checks fonts are
embedded and compares durations. It never modifies or overwrites your originals.

```
Super+c   pick file(s) → pick what to do                  (rofi)
Super+v   convert whatever is on the clipboard             (file, image, rich text, text)
Super+x   the same in a floating kitty window with live image previews (fzf)
```

<p align="center">
  <img src="docs/preview-pdf.png" width="49%" alt="fzf picker previewing the first page of a PDF">
  <img src="docs/preview-video.png" width="49%" alt="fzf picker previewing a video frame with codec info">
</p>

---

## What it can do

It isn't only for PDFs. Every file type gets its own menu of targets:

| From | To |
|---|---|
| **Images** (JPG, PNG, WEBP, AVIF, HEIC, TIFF, BMP, GIF, ICO, JXL, PSD, TGA, QOI, …) | each other, **PDF** (original bytes embedded) or **PDF on A4**, **SVG** (pixel-exact embed *or* real vector trace), **text via OCR** |
| **SVG** | PDF (vector), PNG, PNG @2×, JPG, WEBP |
| **PDF** | DOCX, ODT, PPTX, TXT, Markdown, PNG/JPG/SVG pages, *extract the original embedded images* |
| **Word / ODT / RTF / DOC** | PDF, DOCX, ODT, DOC, RTF, TXT, HTML, EPUB, Markdown, page images |
| **Excel / ODS / CSV** | PDF, XLSX, ODS, XLS, CSV (one per sheet), HTML |
| **PowerPoint / ODP** | PDF, PPTX, ODP, PPT, slide images |
| **Markdown / HTML** | PDF, DOCX, ODT, styled HTML, EPUB, page images |
| **LaTeX** | PDF (tectonic: full LaTeX, `\input`, figures), DOCX, ODT, HTML, Markdown |
| **Video** | MKV/MOV (remuxed, no re-encode), WEBM, animated GIF, MP3, M4A, FLAC, WAV |
| **Audio** | MP3 (V0), FLAC, OGG, OPUS, M4A, WAV |

**PDF tools:** split into pages · extract/reorder pages (`3,1,5-7`, `odd`, `even`, `last`, `8-`) ·
delete pages · rotate · optimize (lossless) · compress (ebook/printer/screen) ·
OCR scans into searchable PDFs · OCR to text · add/remove AES-256 password · repair.

**Merging:** select several files with Tab and morph offers what fits them:

- **Anything → one PDF**, mixing PDFs, images, Word, Markdown, SVG and more, with a bookmark per file. There's an A4 variant too.
- **Word files → one DOCX**, keeping styles (docxcompose).
- **Images → one tall or wide PNG**.
- **CSV, text, audio and video** are joined.

A reorder screen comes before every merge.

Run `morph formats FILE` to see every target for a given file.

## Quality guarantees

| Conversion | How it's verified |
|---|---|
| JPG/PNG → PDF | img2pdf embeds the **original bytes** with no re-encoding; morph extracts them back and compares byte for byte |
| Lossless image ↔ image (PNG, TIFF, WEBP-lossless, BMP, JXL) | decoded and compared pixel by pixel: **0 pixels differ** |
| JPG → JXL | bit-exact JPEG recompression, so the original file can be reconstructed |
| Lossy targets (JPG, AVIF, HEIC, GIF) | PSNR fidelity score shown, q95 with 4:4:4 chroma by default |
| Documents → PDF | LibreOffice with a lossless export filter (no image downsampling, JPEG at 100); checks that **fonts are embedded** and what % of the source words appear in the PDF |
| PDF page tools | pikepdf with no re-rendering; page counts verified |
| Audio/video | remux whenever the codec allows it; durations compared |

Outputs go next to the source. Names never collide (`report_1.pdf`), and
multi-file outputs get their own folder.

## Keys

| Key | Action |
|---|---|
| `Ctrl+j` / `Ctrl+k` | down / up |
| `Ctrl+d` / `Ctrl+u` | page down / up |
| `Enter` / `Ctrl+l` | accept |
| `Tab` | mark the row and move down (multi-select, as in fzf) |
| `Alt+z` | jump to a zoxide directory (or type any path) |
| `Alt+h` / `Ctrl+h` | back |
| `Esc` | quit (closes the Super+x window too) |
| merge order screen | `Alt+j`/`Alt+k` move item · `Alt+r` reverse · `Alt+s` sort by name |

### Finding files

The file picker lists everything at once, no folder-by-folder navigation:

1. the clipboard (if it holds something convertible);
2. files you used with morph before, ranked by frecency;
3. recently opened files on the desktop;
4. files in your most-used zoxide directories;
5. everything else under `$HOME`, streamed in by `fd`, in well under a second.

Type to fuzzy-filter, or type a path.

## Clipboard

- **In:** copy a file in your file manager, an image in the browser, rich text or a
  plain path, then press `Super+v`. Results are saved in `MORPH_CLIP_DIR` (default `~/Downloads/morph/`).
- **Out:** **every result is copied to the clipboard** as a file (paste into a file
  manager, chat or upload dialog) and, for single images, also as image data (paste
  straight into an editor or browser). Set `MORPH_CLIP_RESULT=0` to turn this off.

## Previews (Super+x)

The fzf window runs in **kitty** and shows real images through kitty's graphics
protocol. Other terminals fall back to sixel or Unicode blocks via chafa.

| File | Preview |
|---|---|
| images, HEIC/AVIF/JXL/TIFF/PSD, SVG | the image (auto-rotated) plus size, bit depth, frames, camera and date |
| PDF | rendered first page plus page count, page size, title, encryption |
| video | a frame from 10% in, plus duration, codec, resolution, fps and audio |
| ODT/ODS/ODP | embedded page thumbnail plus text |
| Markdown | rendered with `glow` |
| HTML | rendered with `w3m` |
| code, text, CSV, LaTeX | `bat` with syntax colours; JSON is pretty-printed with `jq` |
| DOCX/XLSX/PPTX | extracted text |
| archives (zip, tar, 7z, rar, iso…) | file listing |
| folders | `eza` tree |
| audio | duration, codec and tags |

Thumbnails are cached in `~/.cache/morph/thumbs`, keyed by path, mtime and size,
and pruned to the newest 400. The preview design was inspired by
[semi710/fzf-preview](https://github.com/semi710/fzf-preview), in particular its
kitty `icat --unicode-placeholder` technique and per-type handlers.

## Command line

```sh
morph                                  # interactive (fzf in a terminal, rofi otherwise)
morph FILE...                          # interactive actions for these files
morph clip                             # interactive, input = clipboard

morph to pdf *.docx                    # convert each
morph to png photo.heic
morph to svg logo.png                  # pixel-exact SVG;  morph to svg:trace logo.png = vector paths
morph to jpg clip                      # convert what's on the clipboard
morph to pdf -o ~/out/ a.md b.html

morph merge a.pdf b.png c.docx -o all.pdf
morph merge --a4 scans/*.jpg -o scans.pdf
morph merge ch1.docx ch2.docx -o book.docx

morph pdf pages report.pdf 3,1,5-7     # extract / reorder
morph pdf remove report.pdf 2
morph pdf rotate report.pdf 90 --pages 1-3
morph pdf compress report.pdf ebook
morph pdf lock report.pdf              # asks for a password
morph pdf images report.pdf            # pull out the original embedded images

morph formats FILE                     # what can FILE become?
morph selftest                         # build fixtures, run everything, verify (241 checks)
morph selftest --ui                    # drive real rofi windows with xdotool (10 key checks)
```

Flags: `--gui`/`--rofi`, `--fzf`, `--tui` (floating kitty window), `-o DIR|FILE`.

## Install

Arch packages (the tools morph drives):

```sh
sudo pacman -S --needed rofi fzf fd zoxide xclip libnotify imagemagick poppler \
  libreoffice-fresh pandoc-cli tectonic ghostscript tesseract tesseract-data-eng \
  ffmpeg libjxl librsvg chafa kitty glow bat w3m eza jq libarchive \
  python-gobject gtk4 uv xdotool
```

Then:

```sh
git clone https://github.com/Anshul-exe/Morph.git
cd Morph
./install.sh                                         # venv + ~/.local/bin/morph + default config
cat extras/i3.conf >> ~/.config/i3/config && i3-msg reload
morph selftest
```

`install.sh` creates a private Python environment in `~/.local/share/morph/venv`
of about 490 MB. Most of that is PyMuPDF and OpenCV, which the PDF→Word converter
needs. **Keep it**: morph uses it every time it runs. `morph.py` re-executes itself
inside that venv automatically, so you never activate anything.

The i3 snippet binds the keys to `~/.local/bin/morph`. With another window manager,
bind the same three commands (`morph --gui`, `morph clip --gui`, `morph --tui`) and
make windows of class `morph-tui` float.

## Configuration

Settings are read from `~/.config/morph/config` as `KEY=value` lines (see
[`extras/config.example`](extras/config.example)). An environment variable with the
same name overrides the file.

| Variable | Default | |
|---|---|---|
| `MORPH_CLIP_DIR` | `~/Downloads/morph` | where results of clipboard conversions are saved |
| `MORPH_ROFI_THEME` | your rofi config | `.rasi` theme for morph's menus |
| `MORPH_CLIP_RESULT` | `1` | copy every result to the clipboard |
| `MORPH_TERMINAL` | kitty → alacritty → xterm | terminal for `--tui` (window class `morph-tui`) |
| `MORPH_PREVIEW_IMAGE` | `auto` | chafa format outside kitty: `sixel`, `symbols`, … |
| `MORPH_DPI` | `300` | PDF → image resolution |
| `MORPH_JPG_QUALITY` | `95` | JPG quality |
| `MORPH_OCR_LANG` | `eng` | tesseract language(s), e.g. `eng+hin` |

## Files

```
morph.py            the whole tool (single file)
LICENSE             MIT
install.sh          venv + symlinks + default config; re-runnable
requirements.txt    Python libraries
extras/i3.conf      hotkeys + floating window rule
extras/config.example   all settings, commented

~/.config/morph/config  your settings
~/.local/share/morph/   venv, frecency history, LibreOffice profile
~/.cache/morph/         clipboard inputs (7-day cleanup), preview thumbnails
~/Downloads/morph/      results of clipboard conversions (MORPH_CLIP_DIR)
```

## Limitations

- **PDF → Word** reconstructs the layout (pdf2docx). Simple documents come back
  nearly identical, but complex layouts can shift.
- **SVG trace** is an approximation by nature. Use *SVG (embedded)* when it must
  look exactly the same.
- **Joining video** without re-encoding needs inputs with the same codec and resolution.
- **Excel merging** isn't supported. Convert to CSV and merge those.
- rofi 2.0 occasionally segfaults. morph reopens the menu once with the same list
  when that happens.

## License

[MIT](LICENSE) © 2026 Anshul Singh Chauhan
