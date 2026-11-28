#!/usr/bin/env python3
"""
morph - convert, merge and transform files: documents, PDFs, images, audio, video.

  Quality first: lossless wherever the formats allow it, and every result is
  integrity-checked (pixel compare, embedded-bytes compare, page counts, text
  coverage, durations...). Originals are never modified or overwritten.

Keys (i3)
  Super+c        pick file(s) -> action               (rofi)
  Super+v        use the clipboard: copied file(s), image, rich text or text
  Super+x        same as Super+c in a floating kitty + fzf window with image previews
  Every result is also copied to the clipboard (file + image data), ready to paste.

Inside the pickers (rofi and fzf)
  Ctrl+j/k  down/up      Ctrl+d/u  page down/up     Ctrl+l / Enter  accept
  Tab  mark row and move down (multi-select)               Esc  quit
  Alt+z  jump to a zoxide directory        Alt+h / Ctrl+h  back
  Merge-order screen:  Alt+j/Alt+k move item   Alt+r reverse   Alt+s sort by name

CLI
  morph                          interactive (fzf in a terminal, rofi otherwise)
  morph FILE...                  interactive actions for these files
  morph clip                     interactive, input = clipboard
  morph to FMT FILE...|clip      convert each   (morph to pdf *.docx, morph to jpg clip)
  morph merge [-o OUT] FILE...   merge into one (type from -o, default PDF)
  morph pdf CMD FILE [ARG]       split|pages|remove|rotate|optimize|compress|ocr|ocrtxt
                                 |lock|unlock|repair|images
  morph formats FILE             list what FILE can become
  morph selftest [--keep]        build sample files, run every conversion, verify all
  morph selftest --ui            live rofi keybinding check (drives rofi with xdotool)
  flags: --gui (rofi)  --fzf  --tui (floating terminal)  -o DIR/FILE

Settings: env vars or KEY=value lines in ~/.config/morph/config (env wins)
     MORPH_CLIP_DIR (~/Downloads/morph)  MORPH_ROFI_THEME  MORPH_DPI (300)
     MORPH_JPG_QUALITY (95)  MORPH_OCR_LANG (eng)  MORPH_TERMINAL (kitty)
     MORPH_CLIP_RESULT (1; 0 = don't copy results)  MORPH_PREVIEW_IMAGE (auto|sixel|symbols)
"""
import os
import sys

# ── run inside the private venv (img2pdf, pikepdf, pdf2docx, vtracer ...) ─────
VENV = os.path.expanduser("~/.local/share/morph/venv")
if (sys.prefix != VENV and os.path.isfile(VENV + "/bin/python")
        and not (len(sys.argv) > 1 and sys.argv[1] == "--_serve-clip")
        and not os.environ.get("MORPH_NO_VENV")):
    os.execv(VENV + "/bin/python",
             [VENV + "/bin/python", os.path.abspath(__file__), *sys.argv[1:]])

import argparse
import base64
import collections
import fcntl
import hashlib
import html
import itertools
import json
import re
import shlex
import shutil
import subprocess as sp
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import warnings
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", message=".*pymupdf_layout.*")

# ── config ─────────────────────────────────────────────────────────────────────
HOME = Path.home()
SCRIPT = Path(os.path.abspath(__file__))
DATA = HOME / ".local/share/morph"
CACHE = HOME / ".cache/morph"
CLIP_IN = CACHE / "clip"


def _load_config():
    """KEY=value lines (MORPH_* only) from ~/.config/morph/config; real env vars win."""
    f = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "morph/config"
    try:
        lines = f.read_text().splitlines()
    except OSError:
        return
    for line in lines:
        k, sep, v = line.strip().partition("=")
        k = k.strip().removeprefix("export ").strip()
        if sep and k.startswith("MORPH_") and not line.lstrip().startswith("#"):
            os.environ.setdefault(k, os.path.expanduser(v.strip().strip("\"'")))


_load_config()
CLIP_OUT = Path(os.path.expanduser(os.environ.get("MORPH_CLIP_DIR", "~/Downloads/morph")))
HIST = Path(os.environ.get("MORPH_HIST", DATA / "history.json"))
LO_PROFILE = DATA / "lo-profile"
ROFI_THEME = Path(os.path.expanduser(os.environ["MORPH_ROFI_THEME"])) if os.environ.get("MORPH_ROFI_THEME") else None
TERMINAL = os.environ.get("MORPH_TERMINAL") or next(
    (t for t in ("kitty --class morph-tui --title morph",          # kitty first: real image previews
                 "alacritty --class morph-tui,morph-tui --title morph -e",
                 "xterm -class morph-tui -T morph -e") if shutil.which(t.split()[0])), "xterm -e")
CLIP_RESULT = os.environ.get("MORPH_CLIP_RESULT", "1") != "0"   # copy every result to the clipboard
DPI = int(os.environ.get("MORPH_DPI", 300))
JPG_Q = int(os.environ.get("MORPH_JPG_QUALITY", 95))
OCR_LANG = os.environ.get("MORPH_OCR_LANG", "eng")
QUIET = bool(os.environ.get("MORPH_QUIET"))          # no notifications (tests)
HAVE_PANDOC = bool(shutil.which("pandoc"))
HAVE_TECTONIC = bool(shutil.which("tectonic"))

# ── formats ────────────────────────────────────────────────────────────────────
ALIAS = {"jpeg": "jpg", "jpe": "jpg", "tif": "tiff", "htm": "html", "xhtml": "html",
         "heif": "heic", "markdown": "md", "oga": "ogg", "svgz": "svg"}
RASTER = {"png", "jpg", "webp", "avif", "heic", "tiff", "bmp", "gif", "ico", "jxl",
          "tga", "ppm", "pgm", "pbm", "pnm", "jp2", "psd", "qoi"}
LOSSLESS_SRC = {"png", "bmp", "tiff", "ppm", "pgm", "pbm", "pnm", "tga", "qoi", "gif", "psd"}
IMG_OUT = ["png", "jpg", "webp", "avif", "heic", "tiff", "bmp", "gif", "ico", "jxl"]
MAGICK_FMT = {"jpg": "JPEG", "tiff": "TIFF", "heic": "HEIC", "avif": "AVIF", "png": "PNG",
              "webp": "WEBP", "bmp": "BMP", "gif": "GIF", "ico": "ICO", "jxl": "JXL"}
CATS = {
    "image": RASTER, "svg": {"svg"}, "pdf": {"pdf"},
    "writer": {"doc", "docx", "docm", "dotx", "odt", "fodt", "rtf", "txt", "wpd", "wps"},
    "web": {"html"}, "md": {"md"}, "tex": {"tex", "latex", "ltx"},
    "calc": {"xls", "xlsx", "xlsm", "ods", "fods", "csv", "tsv"},
    "impress": {"ppt", "pptx", "pps", "ppsx", "odp", "fodp", "key"},
    "audio": {"mp3", "wav", "flac", "ogg", "opus", "m4a", "aac", "wma", "aiff"},
    "video": {"mp4", "mkv", "webm", "mov", "avi", "flv", "wmv", "m4v", "mpg", "mpeg", "3gp"},
}
ICON = {"image": "image-x-generic", "svg": "image-svg+xml", "pdf": "application-pdf",
        "writer": "x-office-document", "web": "text-html", "md": "text-markdown", "tex": "text-x-tex",
        "calc": "x-office-spreadsheet", "impress": "x-office-presentation",
        "audio": "audio-x-generic", "video": "video-x-generic"}
FD_EXT = sorted(set().union(*CATS.values()) | set(ALIAS))
FD_EXCLUDE = ["node_modules", "site-packages", "dist-packages", "__pycache__", "venv",
              ".venv", "go/pkg", "snap", "Steam", "*.egg-info", "lo-profile"]
LO_OUT = {"docx": "docx:MS Word 2007 XML", "doc": "doc:MS Word 97", "odt": "odt:writer8",
          "rtf": "rtf:Rich Text Format", "txt": "txt:Text (encoded):UTF8", "epub": "epub:EPUB",
          "xlsx": "xlsx:Calc MS Excel 2007 XML", "xls": "xls:MS Excel 97", "ods": "ods:calc8",
          "csv": "csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1",
          "pptx": "pptx:Impress MS PowerPoint 2007 XML", "ppt": "ppt:MS PowerPoint 97",
          "odp": "odp:impress8"}
PDF_EXPORT = json.dumps({
    "UseLosslessCompression": {"type": "boolean", "value": "true"},
    "ReduceImageResolution": {"type": "boolean", "value": "false"},
    "Quality": {"type": "long", "value": "100"},
    "ExportBookmarks": {"type": "boolean", "value": "true"},
    "EmbedStandardFonts": {"type": "boolean", "value": "true"},
    "UseTaggedPDF": {"type": "boolean", "value": "true"}}, separators=(",", ":"))
ZIP_FORMATS = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml",
               "odt": "content.xml", "ods": "content.xml", "odp": "content.xml", "epub": "mimetype"}
OLE_FORMATS = {"doc", "xls", "ppt"}


class MorphError(Exception):
    pass


def ext(p):
    e = Path(p).suffix.lower().lstrip(".")
    return ALIAS.get(e, e)


def cat(p):
    e = ext(p)
    for name, s in CATS.items():
        if e in s:
            return name
    return None


def short(p):
    s = str(p)
    return "~" + s[len(str(HOME)):] if s.startswith(str(HOME)) else s


def human(n):
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def is_clip(p):
    try:
        return Path(p).resolve().is_relative_to(CLIP_IN.resolve())
    except OSError:
        return False


def run(cmd, binary=False, timeout=900, **kw):
    cmd = [str(c) for c in cmd]
    try:
        r = sp.run(cmd, capture_output=True, text=not binary, timeout=timeout, **kw)
    except FileNotFoundError:
        raise MorphError(f"'{cmd[0]}' is not installed")
    except sp.TimeoutExpired:
        raise MorphError(f"{Path(cmd[0]).name} timed out")
    if r.returncode != 0:
        msg = r.stderr if not binary else r.stderr.decode(errors="replace")
        out = r.stdout if not binary else r.stdout.decode(errors="replace")
        raise MorphError(f"{Path(cmd[0]).name} failed: {(msg or out).strip()[-500:]}")
    return r.stdout


def unique(p):
    p = Path(p)
    if not p.exists():
        return p
    i = 1
    while True:
        q = p.with_name(f"{p.stem}_{i}{p.suffix}")
        if not q.exists():
            return q
        i += 1


@contextmanager
def flock(name):
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / name, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ── targets: what can a file become ───────────────────────────────────────────
def img_note(src_e, f):
    lossless_src = src_e in LOSSLESS_SRC
    if f in ("png", "tiff"):
        return "lossless"
    if f == "bmp":
        return "lossless (8-bit)"
    if f == "jxl":
        return "lossless · bit-exact JPEG recompression" if src_e == "jpg" else (
            "lossless" if lossless_src else "high quality")
    if f == "webp":
        return "lossless" if lossless_src else "high quality (q95)"
    if f == "jpg":
        return f"high quality (q{JPG_Q}, 4:4:4)" + (" · transparency → white" if src_e in ("png", "webp", "gif", "tiff", "avif", "heic") else "")
    if f in ("avif", "heic"):
        return "high quality · small files"
    if f == "gif":
        return "256 colours (lossy)"
    if f == "ico":
        return "icon 16–256 px"
    return ""


def targets(p):
    """[(tid, label, note)] for a single file."""
    e, c = ext(p), cat(p)
    out = []
    a = lambda *x: out.append(x)
    pages = lambda: (a("png", "PNG pages", f"{DPI} dpi"), a("jpg", "JPG pages", f"{DPI} dpi · q{JPG_Q}"))
    if c == "image":
        a("pdf", "PDF", "lossless · original image embedded, exact size")
        a("pdf:a4", "PDF (A4 page)", "lossless · image fitted on A4")
        for f in IMG_OUT:
            if f != e:
                a(f, f.upper(), img_note(e, f))
        a("svg", "SVG (embedded)", "pixel-exact · image wrapped in SVG")
        a("svg:trace", "SVG (vector trace)", "real vector paths · approximation")
        a("txt:ocr", "Text (OCR)", f"tesseract · {OCR_LANG}")
    elif c == "svg":
        a("pdf", "PDF", "vector · lossless")
        a("png", "PNG", "native size")
        a("png:2x", "PNG (2×)", "hi-dpi render")
        a("jpg", "JPG", f"q{JPG_Q}")
        a("webp", "WEBP", "lossless")
    elif c == "pdf":
        a("docx", "Word (DOCX)", "editable · layout reconstructed")
        a("odt", "OpenDocument (ODT)", "editable · layout reconstructed")
        a("pptx", "PowerPoint (PPTX)", "one slide per page")
        a("txt", "Text", "layout kept")
        if HAVE_PANDOC:
            a("md", "Markdown", "via DOCX + pandoc")
        pages()
        a("svg", "SVG pages", "vector")
        a("extract:images", "Extract embedded images", "originals · lossless")
        for t in PDF_TOOLS:
            a(*t)
    elif c in ("writer", "web", "md"):
        a("pdf", "PDF", "fonts embedded · images lossless")
        opts = [("docx", "Word (DOCX)"), ("odt", "OpenDocument (ODT)")]
        if c == "writer":
            opts += [("doc", "Word 97 (DOC)"), ("rtf", "Rich Text (RTF)"), ("txt", "Plain text"), ("html", "HTML")]
        elif c == "web":
            opts += [("txt", "Plain text")]
        else:
            opts += [("html", "HTML (styled, standalone)")]
        if HAVE_PANDOC:
            opts.append(("epub", "EPUB e-book"))
        if HAVE_PANDOC and c != "md" and e not in ("doc", "wpd", "wps"):
            opts.append(("md", "Markdown"))
        for f, lab in opts:
            if f != e:
                a(f, lab, "pandoc" if f in ("md", "epub") or (c == "md" and f == "docx") else "")
        pages()
    elif c == "tex":
        if HAVE_TECTONIC:
            a("pdf", "PDF", "tectonic · full LaTeX, fonts embedded")
        if HAVE_PANDOC:
            for f, lab in (("docx", "Word (DOCX)"), ("odt", "OpenDocument (ODT)"), ("html", "HTML"),
                           ("md", "Markdown")):
                a(f, lab, "pandoc · structure kept, LaTeX layout not")
        if HAVE_TECTONIC:
            pages()
    elif c == "calc":
        a("pdf", "PDF", "fonts embedded")
        for f, lab in (("xlsx", "Excel (XLSX)"), ("ods", "OpenDocument (ODS)"), ("xls", "Excel 97 (XLS)"),
                       ("csv", "CSV (one per sheet)"), ("html", "HTML")):
            if f != e:
                a(f, lab, "")
    elif c == "impress":
        a("pdf", "PDF", "fonts embedded · images lossless")
        for f, lab in (("pptx", "PowerPoint (PPTX)"), ("odp", "OpenDocument (ODP)"), ("ppt", "PowerPoint 97 (PPT)")):
            if f != e:
                a(f, lab, "")
        pages()
    elif c == "audio":
        for f, n in (("mp3", "V0 VBR"), ("flac", "lossless"), ("wav", "lossless PCM"), ("ogg", "Vorbis q6"),
                     ("opus", "160 kbps"), ("m4a", "AAC 256 kbps")):
            if f != e:
                a(f, f.upper(), n)
    elif c == "video":
        for f, n in (("mp4", "remux if possible (lossless), else H.264 CRF 18"),
                     ("mkv", "remux · lossless"), ("webm", "VP9 / Opus"), ("mov", "remux if possible"),
                     ("gif", "animated · 15 fps"), ("mp3", "audio only"), ("m4a", "audio only"),
                     ("flac", "audio only · lossless"), ("wav", "audio only · lossless")):
            if f != e:
                a(f, f.upper(), n)
    return out


PDF_TOOLS = [
    ("tool:split", "⚙ Split → one PDF per page", "lossless"),
    ("tool:pages", "⚙ Extract / reorder pages", "lossless · e.g. 3,1,5-7"),
    ("tool:remove", "⚙ Delete pages", "lossless"),
    ("tool:rotate", "⚙ Rotate pages", "lossless"),
    ("tool:optimize", "⚙ Optimize size", "lossless"),
    ("tool:compress", "⚙ Compress", "lossy · downsamples images"),
    ("tool:ocr", "⚙ Make searchable (OCR)", "for scans · rasterizes pages"),
    ("tool:ocrtxt", "⚙ OCR → text", "for scans"),
    ("tool:lock", "⚙ Add password", "AES-256"),
    ("tool:unlock", "⚙ Remove password", ""),
    ("tool:repair", "⚙ Repair damaged PDF", ""),
]
PDF_CATS = {"image", "svg", "pdf", "writer", "web", "md", "tex", "calc", "impress"}


def multi_actions(files):
    cats = {cat(f) for f in files}
    exts = {ext(f) for f in files}
    out = []
    a = lambda *x: out.append(x)
    if cats <= PDF_CATS:
        a("merge:pdf", "⊕ Merge → one PDF", "lossless · a bookmark per file")
        if "image" in cats:
            a("merge:pdf-a4", "⊕ Merge → one PDF (images fit A4)", "lossless")
    if cats <= {"writer", "web", "md"} and exts != {"txt"}:
        a("merge:docx", "⊕ Merge → one DOCX", "keeps styles · page break between")
    if cats == {"image"}:
        a("merge:vstack", "⊕ Stack images vertically → PNG", "lossless")
        a("merge:hstack", "⊕ Join images side by side → PNG", "lossless")
    if exts <= {"txt", "md"}:
        a("merge:text", "⊕ Concatenate text", "")
    if exts <= {"csv", "tsv"} and len(exts) == 1:
        a("merge:csv", "⊕ Concatenate CSV", "repeated header removed")
    if cats == {"audio"} and len(exts) == 1:
        a("merge:audio", "⊕ Join audio", "lossless (same codec)")
    if cats == {"video"} and len(exts) == 1:
        a("merge:video", "⊕ Join videos", "lossless (same codec)")
    common, labels = None, {}
    for f in files:                    # a file already in the target format is just skipped
        t = {x[0] for x in targets(f) if not x[0].startswith("tool:")} | {ext(f)}
        labels.update({x[0]: x for x in targets(f)})
        common = t if common is None else common & t
    order = [x[0] for f in files for x in targets(f)]
    for tid in sorted(common or (), key=order.index):
        if tid in labels and not all(ext(f) == tid for f in files):
            _, label, note = labels[tid]
            out.append((tid, f"→ each to {label}", note))
    return out


# ── job / results ──────────────────────────────────────────────────────────────
@dataclass
class Result:
    srcs: list
    action: str
    outs: list = field(default_factory=list)
    checks: list = field(default_factory=list)      # (level, msg)  level: ok|warn|fail|info
    error: str = None

    @property
    def ok(self):
        return self.error is None and bool(self.outs) and not any(l == "fail" for l, _ in self.checks)

    def check(self, level, msg):
        self.checks.append((level, msg))


class Job:
    def __init__(self, outdir=None, params=None):
        self.outdir = Path(outdir).expanduser() if outdir else None
        self.params = params or {}
        (CACHE / "tmp").mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="job-", dir=CACHE / "tmp"))

    def tmp(self):
        return Path(tempfile.mkdtemp(dir=self.root))

    def dest_dir(self, src):
        if self.outdir:
            d = self.outdir
        elif is_clip(src):
            d = CLIP_OUT
        else:
            d = Path(src).resolve().parent
            if not os.access(d, os.W_OK):
                d = CLIP_OUT
        d.mkdir(parents=True, exist_ok=True)
        return d

    def deliver(self, paths, src, stem, label):
        """Move produced files to their final home. Several outputs -> a folder."""
        paths = [Path(p) for p in paths]
        if not paths:
            raise MorphError("conversion produced no output")
        d = self.dest_dir(src)
        if len(paths) == 1:
            dst = unique(d / f"{stem}{paths[0].suffix}")
            shutil.move(paths[0], dst)
            return [dst]
        folder = unique(d / f"{stem}_{label}")
        folder.mkdir()
        res = []
        for p in sorted(paths):
            q = folder / p.name
            shutil.move(p, q)
            res.append(q)
        return res

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


# ── helpers: images ────────────────────────────────────────────────────────────
def img_frames(p):
    try:
        return int(run(["magick", "identify", "-format", "%n\n", p]).split()[0])
    except (MorphError, ValueError, IndexError):
        return 1


def img_info(p, orient=True):
    """(w, h, depth) of first frame, as displayed (EXIF orientation applied)."""
    cmd = ["magick", f"{p}[0]"] + (["-auto-orient"] if orient else []) + ["-format", "%w %h %z", "info:"]
    w, h, z = run(cmd).split()[:3]
    return int(w), int(h), int(z)


def img_compare(a, b, metric, flatten=False):
    """AE -> number of differing pixels, PSNR -> dB. Both sides decoded to PNG first
    (EXIF orientation applied, optional flatten onto white) so any format compares."""
    pre = ["-background", "white", "-alpha", "remove", "-alpha", "off"] if flatten else []
    d = Path(tempfile.mkdtemp(dir=CACHE / "tmp"))
    try:
        pa, pb = d / "a.png", d / "b.png"
        run(["magick", f"{a}[0]", "-auto-orient", *pre, f"PNG:{pa}"])
        run(["magick", f"{b}[0]", "-auto-orient", *pre, f"PNG:{pb}"])
        r = sp.run(["magick", "compare", "-metric", metric, str(pa), str(pb), "null:"],
                   capture_output=True, text=True, timeout=300)
        if r.returncode not in (0, 1):
            raise MorphError(f"compare failed: {r.stderr.strip()[-200:]}")
        out = r.stderr.strip().split()[0] if r.stderr.strip() else "0"
        if out.lower().startswith("inf"):
            return float("inf")
        return float(out)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def to_png(src, job):
    """Decode anything ImageMagick can read into a PNG (lossless w.r.t. decoded pixels)."""
    dst = job.tmp() / (Path(src).stem + ".png")
    if ext(src) == "jxl":
        run(["djxl", src, dst])
    else:
        run(["magick", f"{src}[0]", "-auto-orient", f"PNG:{dst}"])
    return dst


def convert_image(src, f, job, res):
    e = ext(src)
    stem = Path(src).stem
    t = job.tmp()
    dst = t / f"{stem}.{f}"
    if f == "jxl" and e in ("jpg", "png", "gif", "ppm", "pgm", "pnm"):
        run(["cjxl", src, dst, "-e", "7", *(["--lossless_jpeg=1"] if e == "jpg" else ["-d", "0"])])
        return job.deliver([dst], src, stem, f)
    if e == "jxl" and f == "jpg":
        run(["djxl", src, dst])          # reconstructs the original JPEG bit-exactly when possible
        return job.deliver([dst], src, stem, f)
    inp = src if e != "jxl" else to_png(src, job)
    animated = img_frames(inp) > 1 and f in ("gif", "webp")
    args = ["magick", str(inp) if animated else f"{inp}[0]", "-auto-orient"]
    if f == "jpg":
        args += ["-background", "white", "-alpha", "remove", "-alpha", "off",
                 "-quality", str(JPG_Q), "-sampling-factor", "4:4:4"]
    elif f == "webp":
        args += (["-define", "webp:lossless=true", "-define", "webp:exact=true"] if e in LOSSLESS_SRC
                 else ["-quality", "95", "-define", "webp:method=6"])
    elif f == "avif":
        args += ["-quality", "90", "-define", "heic:chroma=444"]
    elif f == "heic":
        args += ["-quality", "92"]
    elif f == "tiff":
        args += ["-compress", "zip"]
    elif f == "jxl":
        args += ["-quality", "100" if e in LOSSLESS_SRC else "95"]
    elif f == "ico":
        w, h, _ = img_info(inp)
        s = max(w, h)
        args += ["-background", "none", "-gravity", "center", "-extent", f"{s}x{s}",
                 "-define", "icon:auto-resize=256,128,64,48,32,16"]
    run(args + [f"{MAGICK_FMT[f]}:{dst}"])
    return job.deliver([dst], src, stem, f)


def verify_image(src, f, out, res):
    e = ext(src)
    try:
        w, h, z = img_info(out)
    except MorphError as ex:
        return res.check("fail", f"output unreadable: {ex}")
    sw, sh, sz = img_info(src)
    if f == "ico":
        sizes = run(["magick", "identify", "-format", "%w ", out]).split()
        return res.check("ok" if "256" in sizes else "warn", f"icon sizes: {', '.join(sizes)} px")
    if (w, h) != (sw, sh):
        return res.check("fail", f"size changed {sw}×{sh} → {w}×{h}")
    res.check("ok", f"dimensions {w}×{h} preserved")
    if f == "jxl" and e == "jpg":
        back = Path(tempfile.mkdtemp(dir=CACHE / "tmp")) / "r.jpg"
        run(["djxl", out, back])
        same = hashlib.sha256(back.read_bytes()).digest() == hashlib.sha256(Path(src).read_bytes()).digest()
        shutil.rmtree(back.parent, ignore_errors=True)
        return res.check("ok" if same else "fail",
                         "bit-exact: original JPEG reconstructable byte-for-byte" if same
                         else "JPEG reconstruction differs")
    lossless = (f in ("png", "tiff") or (f == "bmp" and sz <= 8) or
                (f == "webp" and e in LOSSLESS_SRC and sz <= 8) or
                (f == "jxl" and e in LOSSLESS_SRC and sz <= 16))
    if e == "jxl" and f == "jpg":
        lossless = False
    if lossless:
        ae = img_compare(src, out, "AE")
        res.check("ok" if ae == 0 else "fail",
                  "pixel-identical (0 pixels differ)" if ae == 0 else f"{ae:.0f} pixels differ")
    else:
        psnr = img_compare(src, out, "PSNR", flatten=(f == "jpg"))
        lvl = "ok" if psnr >= 38 or f == "gif" else "warn"
        txt = "identical" if psnr == float("inf") else f"PSNR {psnr:.1f} dB"
        res.check(lvl, f"visual fidelity {txt} (≥40 dB looks identical)")


def images_to_pdf(srcs, job, a4=False, res=None):
    import logging
    import img2pdf
    logging.getLogger("img2pdf").setLevel(logging.ERROR)
    prepared = []
    for s in srcs:
        e = ext(s)
        if e in ("jpg", "png", "tiff", "gif", "jp2") and not (e == "gif" and img_frames(s) > 1):
            prepared.append(Path(s))
        else:
            prepared.append(to_png(s, job))
    kw = {"rotation": img2pdf.Rotation.ifvalid}
    if a4:
        layout = img2pdf.get_layout_fun((img2pdf.mm_to_pt(210), img2pdf.mm_to_pt(297)),
                                        fit=img2pdf.FitMode.into, auto_orient=True)
        kw["layout_fun"] = layout
    fixed = []
    for p in prepared:
        try:
            img2pdf.convert(str(p), **kw)
            fixed.append(p)
        except Exception as ex:      # e.g. 16-bit + alpha, which PDF images cannot carry losslessly
            q = job.tmp() / (p.stem + ".png")
            run(["magick", f"{p}[0]", "-depth", "8", f"PNG:{q}"])
            fixed.append(q)
            if res:
                res.check("warn", f"{p.name}: {type(ex).__name__} → stored as 8-bit")
    pdf = job.tmp() / "images.pdf"
    pdf.write_bytes(img2pdf.convert([str(p) for p in fixed], **kw))
    return pdf, fixed


def verify_images_pdf(pdfp, embedded, res):
    import pikepdf
    from PIL import Image, ImageChops
    with pikepdf.open(pdfp) as pdf:
        n = len(pdf.pages)
        multi = any(ext(p) == "tiff" and img_frames(p) > 1 for p in embedded)
        if not multi:
            res.check("ok" if n == len(embedded) else "fail", f"valid PDF, {n} page(s)")
        else:
            res.check("ok", f"valid PDF, {n} page(s)")
            return
        exact = 0
        for page, src in zip(pdf.pages, embedded):
            xo = list(page.images.values())
            if not xo:
                continue
            try:
                if ext(src) == "jpg":
                    if xo[0].read_raw_bytes() == Path(src).read_bytes():
                        exact += 1
                    continue
                a = pikepdf.PdfImage(xo[0]).as_pil_image()
                b = Image.open(src)
                if b.mode in ("I;16", "I", "F") or a.size != b.size:
                    continue
                if ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None:
                    exact += 1
            except Exception:
                pass
        if exact == len(embedded):
            res.check("ok", "embedded images byte/pixel-identical to originals")
        else:
            res.check("info", f"{exact}/{len(embedded)} images verified pixel-identical")


def svg_embed(src, job):
    e = ext(src)
    mime = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp"}.get(e)
    data_path = Path(src) if mime else to_png(src, job)
    mime = mime or "image/png"
    w, h, _ = img_info(data_path)
    b64 = base64.b64encode(data_path.read_bytes()).decode()
    dst = job.tmp() / (Path(src).stem + ".svg")
    dst.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{w}" height="{h}" viewBox="0 0 {w} {h}">\n'
        f'<image width="{w}" height="{h}" preserveAspectRatio="none" '
        f'xlink:href="data:{mime};base64,{b64}"/>\n</svg>\n')
    return dst, data_path


def svg_trace(src, job):
    import vtracer
    inp = to_png(src, job)                    # vtracer reads few formats; also bakes EXIF orientation
    dst = job.tmp() / (Path(src).stem + ".svg")
    vtracer.convert_image_to_svg_py(str(inp), str(dst), colormode="color", hierarchical="stacked",
                                    mode="spline", filter_speckle=4, color_precision=7,
                                    layer_difference=12, corner_threshold=60, length_threshold=4.0,
                                    max_iterations=10, splice_threshold=45, path_precision=3)
    return dst


def render_svg(svg, dst, w=None, h=None, zoom=None, fmt="png"):
    cmd = ["rsvg-convert", "-f", fmt, "-o", dst]
    if w:
        cmd += ["-w", w, "-h", h]
    if zoom:
        cmd += ["-z", zoom]
    run(cmd + [svg])


# ── helpers: documents ─────────────────────────────────────────────────────────
def lo_spec(c, f):
    if f == "pdf":
        app = {"calc": "calc", "impress": "impress"}.get(c, "writer")
        return f"pdf:{app}_pdf_Export:{PDF_EXPORT}"
    if f == "html":
        return "html:HTML (StarCalc)" if c == "calc" else "html:HTML (StarWriter)"
    return LO_OUT[f]


def lo_infilter(p):
    c, e = cat(p), ext(p)
    if c in ("web", "md"):
        return "HTML (StarWriter)"
    if e == "csv":
        return "CSV:44,34,76,1"
    if e == "tsv":
        return "CSV:9,34,76,1"
    if e == "pdf":
        return "impress_pdf_import"
    return None


def lo_convert(srcs, spec, job, infilter=None):
    """Batch-convert with headless LibreOffice. Returns {src: [outputs]}."""
    srcs = [Path(s) for s in srcs]
    result = {}
    batches, cur, stems = [], [], set()
    for s in srcs:                       # same stem twice would collide in one outdir
        if s.stem in stems:
            batches.append(cur)
            cur, stems = [], set()
        cur.append(s)
        stems.add(s.stem)
    batches.append(cur)
    for batch in filter(None, batches):
        outd = job.tmp()
        cmd = ["soffice", f"-env:UserInstallation={LO_PROFILE.as_uri()}", "--headless", "--invisible",
               "--norestore", "--nologo", "--nodefault", "--nolockcheck"]
        if infilter:
            cmd.append(f"--infilter={infilter}")
        cmd += ["--convert-to", spec, "--outdir", outd, *batch]
        with flock("lo.lock"):
            try:
                r = sp.run([str(c) for c in cmd], capture_output=True, text=True, timeout=900)
            except sp.TimeoutExpired:
                raise MorphError("LibreOffice timed out")
        produced = list(outd.iterdir())
        for s in batch:
            if spec.startswith("csv:"):
                mine = [p for p in produced if p.stem == s.stem or p.stem.startswith(s.stem + "-")]
            else:
                mine = [p for p in produced if p.stem == s.stem]
            if not mine:
                raise MorphError(f"LibreOffice could not convert {s.name}: "
                                 f"{(r.stderr or r.stdout).strip()[-300:] or 'no output'}")
            result[s] = mine
    return result


PANDOC_READ = {"docx": "docx", "odt": "odt", "html": "html", "md": "gfm", "rtf": "rtf",
               "tex": "latex", "epub": "epub"}


def _has_title(p):
    try:
        head = Path(p).read_bytes()[:20000].decode(errors="ignore")
    except OSError:
        return False
    return bool(re.search(r"^# |<title>[^<]+</title>|<dc:title>[^<]+", head, re.M))


MD_CSS = """body{font-family:'DejaVu Sans',Helvetica,Arial,sans-serif;line-height:1.5;max-width:46em;
margin:2em auto;padding:0 1em;color:#222}code,pre{font-family:'DejaVu Sans Mono',monospace;background:#f4f4f4}
pre{padding:.8em;overflow:auto}table{border-collapse:collapse}td,th{border:1px solid #bbb;padding:.3em .6em}
th{background:#eee}img{max-width:100%}blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1em;color:#555}"""


def md_to_html(src, job):
    dst = job.tmp() / (Path(src).stem + ".html")
    if HAVE_PANDOC:
        run(["pandoc", "-f", "gfm", "-t", "html5", "-s", "--embed-resources", "--metadata",
             f"pagetitle={Path(src).stem}", "-c", "/dev/null", src, "-o", dst],
            cwd=Path(src).parent)
        txt = dst.read_text()
        dst.write_text(txt.replace("</head>", f"<style>{MD_CSS}</style></head>", 1))
    else:
        import markdown
        body = markdown.markdown(Path(src).read_text(errors="replace"),
                                 extensions=["extra", "sane_lists", "toc", "codehilite"])
        dst.write_text(f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(Path(src).stem)}'
                       f'</title><style>{MD_CSS}</style></head><body>{body}</body></html>')
    return dst


def pdf_npages(p, password=None):
    import pikepdf
    with pikepdf.open(p, password=password or "") as pdf:
        return len(pdf.pages)


def pdf_render(pdf, f, job, stem):
    t = job.tmp()
    dev = {"png": "-png", "jpg": "-jpeg"}[f]
    extra = ["-jpegopt", f"quality={JPG_Q},optimize=y"] if f == "jpg" else []
    if pdf_npages(pdf) == 1:
        run(["pdftocairo", dev, "-singlefile", "-r", DPI, *extra, pdf, t / stem])
    else:
        run(["pdftocairo", dev, "-r", DPI, *extra, pdf, t / stem])
    return sorted(t.glob(f"*.{f}"))


def pdf_to_svgs(pdf, job, stem):
    t = job.tmp()
    n = pdf_npages(pdf)
    for i in range(1, n + 1):
        name = f"{stem}.svg" if n == 1 else f"{stem}-{i:0{len(str(n))}d}.svg"
        run(["pdftocairo", "-svg", "-f", i, "-l", i, pdf, t / name])
    return sorted(t.glob("*.svg"))


def pdf_to_docx(src, job):
    import logging
    from pdf2docx import Converter
    logging.disable(logging.WARNING)
    dst = job.tmp() / (Path(src).stem + ".docx")
    cv = Converter(str(src))
    try:
        cv.convert(str(dst))
    finally:
        cv.close()
        logging.disable(logging.NOTSET)
    return dst


def tex_to_pdf(src, job):
    """Compile LaTeX with tectonic (self-contained, fetches packages on demand) in the
    file's own directory so \\input / \\includegraphics / .bib paths resolve."""
    if not HAVE_TECTONIC:
        raise MorphError("tectonic is not installed (sudo pacman -S tectonic)")
    src = Path(src)
    if "\\documentclass" not in src.read_text(errors="replace"):
        raise MorphError(f"{src.name} has no \\documentclass - it's a fragment; convert the main .tex that \\inputs it")
    outd = job.tmp()
    r = sp.run(["tectonic", "-X", "compile", "--keep-logs", "--outdir", str(outd), str(src)],
               capture_output=True, text=True, timeout=900, cwd=src.parent)
    pdf = outd / f"{src.stem}.pdf"
    if r.returncode != 0 or not pdf.exists():
        err = [l for l in (r.stdout + "\n" + r.stderr).splitlines() if l.startswith(("error", "!"))]
        raise MorphError("LaTeX failed: " + (" | ".join(err[:3]) or (r.stderr or r.stdout).strip()[-300:]))
    return pdf


def tex_words(src):
    """Rough prose of a .tex file (commands, comments and math stripped) for coverage checks."""
    s = Path(src).read_text(errors="replace")
    s = re.sub(r"(?<!\\)%.*", "", s)
    m = re.search(r"\\begin\{document\}(.*)\\end\{document\}", s, re.S)
    s = m.group(1) if m else s
    s = re.sub(r"\$\$.*?\$\$|\$.*?\$|\\\[.*?\\\]", " ", s, flags=re.S)
    s = re.sub(r"\\(begin|end|label|ref|cite|includegraphics|usepackage|documentclass|input|include|"
               r"bibliography\w*|vspace|hspace|setlength|newcommand|renewcommand)\*?(\[[^\]]*\])?\{[^}]*\}", " ", s)
    s = re.sub(r"\\[a-zA-Z@]+\*?", " ", s)
    return re.sub(r"[{}\[\]~&\\]", " ", s)


# ── text extraction (for content-preservation checks) ─────────────────────────
def _strip_xml(xml, para_tags):
    for t in para_tags:
        xml = xml.replace(t, "\n")
    xml = re.sub(r"<(w:tab|w:br|text:s|text:tab|text:line-break|a:br)\b[^>]*/>", " ", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def text_of(p):
    p, e = Path(p), ext(p)
    try:
        if e == "pdf":
            return sp.run(["pdftotext", "-enc", "UTF-8", str(p), "-"], capture_output=True,
                          text=True, timeout=300).stdout
        if e in ("docx", "docm", "dotx"):
            with zipfile.ZipFile(p) as z:
                return _strip_xml(z.read("word/document.xml").decode(), ["</w:p>"])
        if e in ("odt", "ods", "odp"):
            with zipfile.ZipFile(p) as z:
                return _strip_xml(z.read("content.xml").decode(), ["</text:p>", "</text:h>"])
        if e == "pptx":
            with zipfile.ZipFile(p) as z:
                names = sorted(n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n))
                return "\n".join(_strip_xml(z.read(n).decode(), ["</a:p>"]) for n in names)
        if e == "xlsx":
            with zipfile.ZipFile(p) as z:
                parts = [n for n in z.namelist() if n == "xl/sharedStrings.xml" or n.startswith("xl/worksheets/sheet")]
                return "\n".join(_strip_xml(z.read(n).decode(), ["</si>", "</c>"]) for n in parts)
        if e == "epub":
            with zipfile.ZipFile(p) as z:
                return "\n".join(re.sub(r"<[^>]+>", " ", z.read(n).decode(errors="replace"))
                                 for n in z.namelist() if n.endswith((".xhtml", ".html")))
        if e == "md":
            s = p.read_text(errors="replace")
            s = re.sub(r"\]\([^)]*\)", "]", s)            # link targets
            s = re.sub(r"^```\S*", "", s, flags=re.M)       # code-fence info strings
            return s
        if e in ("txt", "csv", "tsv"):
            return p.read_text(errors="replace")
        if e == "html":
            s = p.read_text(errors="replace")
            s = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", s)
            return html.unescape(re.sub(r"<[^>]+>", " ", s))
    except Exception:
        return None
    return None


def words(s):
    s = unicodedata.normalize("NFKC", s or "").lower()
    return collections.Counter(w for w in re.findall(r"\w+", s) if not w.isdigit() or len(w) > 1)


def check_coverage(src_text, out_text, res, what="text"):
    a, b = words(src_text), words(out_text)
    total = sum(a.values())
    if total < 5:
        return
    kept = sum(min(n, b[w]) for w, n in a.items())
    pct = 100 * kept / total
    lvl = "ok" if pct >= 97 else "warn"
    res.check(lvl, f"{what}: {pct:.1f}% of {total} words preserved")


def check_pdf(p, res, expect=None, password=None):
    import pikepdf
    try:
        with pikepdf.open(p, password=password or "") as pdf:
            n = len(pdf.pages)
    except Exception as ex:
        res.check("fail", f"invalid PDF: {ex}")
        return None
    if expect is not None and n != expect:
        res.check("fail", f"{n} pages, expected {expect}")
    else:
        res.check("ok", f"valid PDF, {n} page{'s' if n != 1 else ''}")
    return n


def check_fonts(p, res):
    try:
        out = sp.run(["pdffonts", str(p)], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return
    rows = [l.split() for l in out.splitlines()[2:] if l.strip()]
    if not rows:
        return
    bad = sorted({r[0] for r in rows if len(r) >= 6 and r[-5] == "no"})
    if bad:
        res.check("warn", f"{len(bad)} font(s) not embedded: {', '.join(bad[:3])}")
    else:
        res.check("ok", f"all {len(rows)} fonts embedded")


def check_container(p, res):
    e = ext(p)
    if e in ZIP_FORMATS:
        try:
            with zipfile.ZipFile(p) as z:
                bad = z.testzip()
                if bad or ZIP_FORMATS[e] not in z.namelist():
                    return res.check("fail", f"corrupt {e.upper()} container")
            res.check("ok", f"valid {e.upper()} container")
        except zipfile.BadZipFile:
            res.check("fail", f"not a valid {e.upper()} file")
    elif e in OLE_FORMATS:
        ok = Path(p).read_bytes()[:8] == bytes.fromhex("D0CF11E0A1B11AE1")
        res.check("ok" if ok else "fail", f"valid {e.upper()} (OLE) file" if ok else "bad OLE header")
    elif e == "rtf":
        ok = Path(p).read_bytes()[:5] == b"{\\rtf"
        res.check("ok" if ok else "fail", "valid RTF" if ok else "bad RTF header")
    elif e in ("txt", "csv", "md", "html"):
        try:
            Path(p).read_text(encoding="utf-8")
            res.check("ok", "valid UTF-8 text")
        except UnicodeDecodeError:
            res.check("warn", "not valid UTF-8")


# ── helpers: audio / video ─────────────────────────────────────────────────────
def probe(p):
    out = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p])
    j = json.loads(out)
    v = next((s for s in j.get("streams", []) if s["codec_type"] == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in j.get("streams", []) if s["codec_type"] == "audio"), None)
    return j, v, a


def duration(p):
    j, _, _ = probe(p)
    try:
        return float(j["format"]["duration"])
    except (KeyError, ValueError):
        return None


REMUX_OK = {"mp4": ({"h264", "hevc", "av1", "mpeg4", "vp9"}, {"aac", "mp3", "ac3", "eac3", "opus", "alac", "flac"}),
            "mov": ({"h264", "hevc", "mpeg4", "prores", "mjpeg"}, {"aac", "alac", "mp3", "ac3", "pcm_s16le"}),
            "webm": ({"vp8", "vp9", "av1"}, {"opus", "vorbis"})}


def convert_av(src, f, job, res):
    j, v, a = probe(src)
    vc, ac = (v or {}).get("codec_name"), (a or {}).get("codec_name")
    stem = Path(src).stem
    dst = job.tmp() / f"{stem}.{f}"
    base = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", src]
    if f == "gif":
        vf = ("fps=15,scale='min(720,iw)':-2:flags=lanczos,split[a][b];"
              "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a")
        run(base + ["-vf", vf, "-loop", "0", dst])
        res.check("info", "GIF: 15 fps, ≤720 px wide, 256 colours")
    elif f in ("mp4", "mkv", "webm", "mov"):
        if not v:
            raise MorphError("no video stream")
        if f == "mkv":
            run(base + ["-map", "0", "-c", "copy", dst])
            res.check("ok", "remuxed: streams copied bit-for-bit")
        else:
            okv, oka = REMUX_OK[f]
            fast = ["-movflags", "+faststart"] if f in ("mp4", "mov") else []
            if vc in okv and (ac is None or ac in oka):
                run(base + ["-map", "0:v", "-map", "0:a?", "-c", "copy", *fast, dst])
                res.check("ok", "remuxed: streams copied bit-for-bit")
            else:
                if f == "webm":
                    venc = ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-row-mt", "1"]
                    aenc = ["-c:a", "copy"] if ac in oka else ["-c:a", "libopus", "-b:a", "160k"]
                else:
                    venc = ["-c:v", "libx264", "-crf", "18", "-preset", "slow", "-pix_fmt", "yuv420p"]
                    aenc = ["-c:a", "copy"] if ac in oka else ["-c:a", "aac", "-b:a", "192k"]
                run(base + ["-map", "0:v:0", "-map", "0:a?", *venc, *aenc, *fast, dst])
                res.check("info", f"re-encoded video ({vc} not allowed in {f.upper()})")
    else:
        if not a:
            raise MorphError("no audio stream")
        bits = int(a.get("bits_per_raw_sample") or a.get("bits_per_sample") or 16)
        enc = {"mp3": ["-c:a", "copy"] if ac == "mp3" else ["-c:a", "libmp3lame", "-q:a", "0"],
               "m4a": ["-c:a", "copy"] if ac in ("aac", "alac") else ["-c:a", "aac", "-b:a", "256k"],
               "flac": ["-c:a", "flac", "-compression_level", "8"],
               "wav": ["-c:a", "pcm_s24le" if bits > 16 else "pcm_s16le"],
               "ogg": ["-c:a", "copy"] if ac == "vorbis" else ["-c:a", "libvorbis", "-q:a", "6"],
               "opus": ["-c:a", "copy"] if ac == "opus" else ["-c:a", "libopus", "-b:a", "160k"]}[f]
        if f == "flac" and a.get("sample_fmt") in ("flt", "fltp", "dbl", "dblp"):
            enc += ["-sample_fmt", "s32"]
        run(base + ["-map", "0:a:0", "-vn", "-map_metadata", "0", *enc, dst])
        if enc[1] == "copy":
            res.check("ok", "audio stream copied bit-for-bit")
    return job.deliver([dst], src, stem, f)


def verify_av(src, out, res, expect=None):
    try:
        d_out = duration(out)
        _, v, a = probe(out)
    except MorphError as ex:
        return res.check("fail", f"output unreadable: {ex}")
    d_src = expect if expect is not None else duration(src)
    if d_src and d_out:
        diff = abs(d_out - d_src)
        lvl = "ok" if diff <= max(0.15, 0.02 * d_src) else "warn"
        res.check(lvl, f"duration {d_out:.2f}s (source {d_src:.2f}s)")
    streams = ", ".join(filter(None, [v and f"video {v['codec_name']} {v.get('width')}×{v.get('height')}",
                                      a and f"audio {a['codec_name']}"]))
    res.check("ok" if streams else "fail", f"streams: {streams or 'none'}")


# ── convert one file ──────────────────────────────────────────────────────────
def convert(src, tid, job):
    src = Path(src)
    res = Result([src], tid)
    try:
        f = tid.split(":")[0]
        c, e, stem = cat(src), ext(src), src.stem
        if tid.startswith("tool:"):
            pdf_tool(src, tid[5:], job, res)
            return res
        if c == "image":
            if tid in ("pdf", "pdf:a4"):
                pdf, emb = images_to_pdf([src], job, a4=tid == "pdf:a4", res=res)
                res.outs = job.deliver([pdf.rename(pdf.with_name(stem + ".pdf"))], src, stem, f)
                verify_images_pdf(res.outs[0], emb, res)
            elif tid == "svg":
                svg, data = svg_embed(src, job)
                res.outs = job.deliver([svg], src, stem, f)
                txt = res.outs[0].read_text()
                m = re.search(r"base64,([^\"]+)\"", txt)
                same = m and base64.b64decode(m.group(1)) == data.read_bytes()
                res.check("ok" if same else "fail", "embedded image byte-identical" if same else "embedded data mismatch")
                png = job.tmp() / "check.png"
                render_svg(res.outs[0], png)
                res.check("ok", "SVG renders correctly")
            elif tid == "svg:trace":
                res.outs = job.deliver([svg_trace(src, job)], src, stem, f)
                w, h, _ = img_info(src)
                png = job.tmp() / "check.png"
                render_svg(res.outs[0], png, w, h)
                psnr = img_compare(src, png, "PSNR", flatten=True)
                paths = res.outs[0].read_text().count("<path")
                res.check("ok", f"valid SVG, {paths} vector paths")
                res.check("info", f"trace similarity PSNR {psnr:.1f} dB (tracing is approximate by nature)")
            elif tid == "txt:ocr":
                inp = src if e in ("png", "jpg", "tiff", "bmp") else to_png(src, job)
                text = run(["tesseract", inp, "-", "-l", OCR_LANG])
                out = job.tmp() / f"{stem}.txt"
                out.write_text(text)
                res.outs = job.deliver([out], src, stem, f)
                n = len(text.split())
                res.check("ok" if n else "warn", f"{n} words recognised")
            else:
                res.outs = convert_image(src, f, job, res)
                verify_image(src, f, res.outs[0], res)
        elif c == "svg":
            out = job.tmp() / f"{stem}.{f}"
            if f == "pdf":
                render_svg(src, out, fmt="pdf")
            elif f == "png":
                render_svg(src, out, zoom=2 if tid == "png:2x" else None)
            else:
                png = job.tmp() / f"{stem}.png"
                render_svg(src, png)
                if f == "jpg":
                    run(["magick", png, "-background", "white", "-alpha", "remove", "-alpha", "off",
                         "-quality", JPG_Q, "-sampling-factor", "4:4:4", f"JPEG:{out}"])
                else:
                    run(["magick", png, "-define", "webp:lossless=true", "-define", "webp:exact=true", f"WEBP:{out}"])
            res.outs = job.deliver([out], src, stem + ("@2x" if tid == "png:2x" else ""), f)
            if f == "pdf":
                check_pdf(res.outs[0], res, expect=1)
            else:
                w, h, _ = img_info(res.outs[0])
                res.check("ok", f"rendered {w}×{h}")
                if f == "webp":
                    ae = img_compare(png, res.outs[0], "AE")
                    res.check("ok" if ae == 0 else "fail", "lossless vs render (0 pixels differ)" if ae == 0 else f"{ae} px differ")
        elif c == "pdf":
            n = pdf_npages(src)
            if f in ("docx", "odt", "md"):
                docx = pdf_to_docx(src, job)
                if f == "docx":
                    out = docx
                elif f == "odt":
                    out = lo_convert([docx], LO_OUT["odt"], job)[docx][0]
                else:
                    out = job.tmp() / f"{stem}.md"
                    run(["pandoc", docx, "-t", "gfm", "-o", out, f"--extract-media={job.dest_dir(src) / (stem + '_media')}"])
                res.outs = job.deliver([out], src, stem, f)
                if f != "md":
                    check_container(res.outs[0], res)
                check_coverage(text_of(src), text_of(res.outs[0]), res)
                res.check("info", "PDF→editable is a reconstruction: complex layouts may shift")
            elif f == "pptx":
                outs = lo_convert([src], LO_OUT["pptx"], job, infilter="impress_pdf_import")[src]
                res.outs = job.deliver(outs, src, stem, f)
                check_container(res.outs[0], res)
                slides = len([x for x in zipfile.ZipFile(res.outs[0]).namelist()
                              if re.match(r"ppt/slides/slide\d+\.xml$", x)])
                res.check("ok" if slides == n else "fail", f"{slides} slides for {n} pages")
            elif f == "txt":
                out = job.tmp() / f"{stem}.txt"
                run(["pdftotext", "-layout", "-enc", "UTF-8", src, out])
                res.outs = job.deliver([out], src, stem, f)
                check_coverage(text_of(src), res.outs[0].read_text(), res)
            elif f in ("png", "jpg"):
                res.outs = job.deliver(pdf_render(src, f, job, stem), src, stem, f)
                res.check("ok" if len(res.outs) == n else "fail", f"{len(res.outs)} image(s) for {n} page(s) at {DPI} dpi")
                img_info(res.outs[0])
            elif f == "svg":
                res.outs = job.deliver(pdf_to_svgs(src, job, stem), src, stem, f)
                import xml.etree.ElementTree as ET
                for o in res.outs:
                    ET.parse(o)
                res.check("ok" if len(res.outs) == n else "fail", f"{len(res.outs)} valid SVG(s) for {n} page(s)")
            elif tid == "extract:images":
                t = job.tmp()
                listing = run(["pdfimages", "-list", src]).splitlines()[2:]
                if not listing:
                    raise MorphError("this PDF contains no embedded images")
                run(["pdfimages", "-all", "-p", src, t / stem])
                files = sorted(t.iterdir())
                res.outs = job.deliver(files, src, stem, "images")
                res.check("ok" if len(files) == len(listing) else "warn",
                          f"{len(files)} image(s) extracted in original encoding")
        elif c in ("writer", "web", "md", "calc", "impress"):
            convert_doc_batch([src], tid, job, {src: res})
        elif c == "tex":
            if f in ("pdf", "png", "jpg"):
                pdf = tex_to_pdf(src, job)
                outs = [pdf] if f == "pdf" else pdf_render(pdf, f, job, stem)
                res.outs = job.deliver(outs, src, stem, f)
                if f == "pdf":
                    check_pdf(res.outs[0], res)
                    check_fonts(res.outs[0], res)
                    check_coverage(tex_words(src), text_of(res.outs[0]), res, "prose")
                else:
                    res.check("ok", f"{len(res.outs)} page image(s) at {DPI} dpi")
            else:
                out = job.tmp() / f"{stem}.{f}"
                extra = ["-t", "gfm"] if f == "md" else (["-s", "--embed-resources"] if f == "html" else [])
                run(["pandoc", "-f", "latex", src, *extra, "-o", out], cwd=src.parent)
                res.outs = job.deliver([out], src, stem, f)
                check_container(res.outs[0], res)
                check_coverage(tex_words(src), text_of(res.outs[0]), res, "prose")
        elif c in ("audio", "video"):
            res.outs = convert_av(src, f, job, res)
            if f != "gif":
                verify_av(src, res.outs[0], res)
            else:
                res.check("ok", f"{img_frames(res.outs[0])} frames")
        else:
            raise MorphError(f"don't know how to convert .{e}")
    except MorphError as ex:
        res.error = str(ex)
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as ex:                   # incl. Rust panics from vtracer; keep going
        res.error = f"{type(ex).__name__}: {ex}"
    return res


def convert_doc_batch(srcs, tid, job, results):
    """Office-type conversions, batched through one LibreOffice call where possible."""
    f = tid.split(":")[0]
    lo_jobs = collections.defaultdict(list)    # (spec, infilter) -> [(orig_src, lo_input)]
    for src in srcs:
        res, c = results[src], cat(src)
        try:
            if HAVE_PANDOC and (f in ("md", "epub") or (c == "md" and f == "docx")):
                out = job.tmp() / f"{src.stem}.{f}"
                inp = src
                if ext(src) not in PANDOC_READ:            # doc/txt/wpd…: LibreOffice → DOCX first
                    inp = lo_convert([src], LO_OUT["docx"], job)[src][0]
                args = ["pandoc", "-f", PANDOC_READ[ext(inp)], inp, "-o", out]
                if f == "md":
                    args += ["-t", "gfm", f"--extract-media={job.dest_dir(src) / (src.stem + '_media')}"]
                if f == "epub":
                    args += ["--metadata", f"title={src.stem}"] if not _has_title(inp) else []
                run(args, cwd=src.parent)
                res.outs = job.deliver([out], src, src.stem, f)
                continue
            if c == "md" and f == "html":
                res.outs = job.deliver([md_to_html(src, job)], src, src.stem, f)
                continue
            inp = md_to_html(src, job) if c == "md" else src
            if f in ("png", "jpg"):
                spec = lo_spec(c, "pdf")
            else:
                spec = lo_spec(c, f)
            lo_jobs[(spec, lo_infilter(src))].append((src, inp))
        except Exception as ex:
            res.error = str(ex)
    for (spec, infilter), pairs in lo_jobs.items():
        try:
            outs = lo_convert([p[1] for p in pairs], spec, job, infilter)
        except MorphError as ex:
            for src, _ in pairs:
                results[src].error = str(ex)
            continue
        for src, inp in pairs:
            res = results[src]
            try:
                produced = outs[inp]
                if f in ("png", "jpg"):
                    produced = pdf_render(produced[0], f, job, src.stem)
                res.outs = job.deliver(produced, src, src.stem, f)
            except Exception as ex:
                res.error = str(ex)
    for src in srcs:
        res = results[src]
        if res.error or not res.outs:
            continue
        try:
            verify_doc(src, f, res)
        except Exception as ex:
            res.check("warn", f"verification incomplete: {ex}")


def verify_doc(src, f, res):
    out = res.outs[0]
    src_text = text_of(src)
    if f == "pdf":
        check_pdf(out, res)
        check_fonts(out, res)
        check_coverage(src_text, text_of(out), res)
    elif f in ("png", "jpg"):
        w, h, _ = img_info(out)
        res.check("ok", f"{len(res.outs)} page image(s), {w}×{h} at {DPI} dpi")
    else:
        for o in res.outs:
            check_container(o, res)
        out_text = "\n".join(text_of(o) or "" for o in res.outs)
        if src_text and out_text.strip():
            check_coverage(src_text, out_text, res)


def run_convert(files, tid, job):
    files = [Path(f) for f in files]
    results = {f: Result([f], tid) for f in files}
    docs = [f for f in files if cat(f) in ("writer", "web", "md", "calc", "impress") and ext(f) != tid]
    if docs:
        convert_doc_batch(docs, tid, job, results)
    for f in files:
        if ext(f) == tid:
            results[f] = Result([f], tid, outs=[f], checks=[("info", f"already {tid.upper()} - left as is")])
        elif f not in docs:
            results[f] = convert(f, tid, job)
    return [results[f] for f in files]


# ── PDF tools ──────────────────────────────────────────────────────────────────
def parse_pages(spec, n):
    """'1-3,5,8-' / 'odd' / 'even' / 'last' / '5-1' -> list of 0-based indices (order kept)."""
    spec = (spec or "").strip().lower().replace(" ", "")
    if spec in ("", "all", "*"):
        return list(range(n))
    if spec == "odd":
        return list(range(0, n, 2))
    if spec == "even":
        return list(range(1, n, 2))
    out = []
    for part in spec.split(","):
        part = part.replace("last", str(n)).replace("end", str(n))
        m = re.fullmatch(r"(\d*)-(\d*)", part)
        if m:
            a = int(m.group(1) or 1)
            b = int(m.group(2) or n)
            rng = range(a, b + 1) if a <= b else range(a, b - 1, -1)
            out += [i - 1 for i in rng]
        elif part.isdigit():
            out.append(int(part) - 1)
        else:
            raise MorphError(f"bad page spec '{part}'")
    bad = [i + 1 for i in out if not 0 <= i < n]
    if bad:
        raise MorphError(f"page(s) {bad} out of range (1–{n})")
    return out


def pdf_tool(src, tool, job, res):
    import pikepdf
    p = job.params
    stem = src.stem
    t = job.tmp()
    pw = p.get("password")
    if tool == "unlock":
        pdf = pikepdf.open(src, password=pw or "")
    elif tool in ("repair",):
        pdf = pikepdf.open(src, attempt_recovery=True)
    else:
        try:
            pdf = pikepdf.open(src)
        except pikepdf.PasswordError:
            raise MorphError("PDF is password-protected - use 'Remove password' first")
    n = len(pdf.pages)
    size0 = src.stat().st_size
    if tool == "split":
        w = len(str(n))
        for i, page in enumerate(pdf.pages, 1):
            o = pikepdf.new()
            o.pages.append(page)
            o.save(t / f"{stem}_p{i:0{w}d}.pdf")
        res.outs = job.deliver(sorted(t.iterdir()), src, stem, "split")
        ok = all(pdf_npages(o) == 1 for o in res.outs)
        res.check("ok" if ok and len(res.outs) == n else "fail", f"{len(res.outs)} single-page PDFs")
    elif tool in ("pages", "remove"):
        sel = parse_pages(p.get("pages"), n)
        if tool == "remove":
            drop = set(sel)
            sel = [i for i in range(n) if i not in drop]
            if not sel:
                raise MorphError("that would delete every page")
        o = pikepdf.new()
        for i in sel:
            o.pages.append(pdf.pages[i])
        out = t / f"{stem}_{'pages' if tool == 'pages' else 'trimmed'}.pdf"
        o.save(out)
        res.outs = job.deliver([out], src, out.stem, "pdf")
        check_pdf(res.outs[0], res, expect=len(sel))
        res.check("info", "pages: " + ",".join(str(i + 1) for i in sel[:30]) + ("…" if len(sel) > 30 else ""))
    elif tool == "rotate":
        ang = int(p.get("angle", 90))
        sel = parse_pages(p.get("pages"), n)
        before = [int(pdf.pages[i].obj.get("/Rotate", 0)) for i in range(n)]
        for i in sel:
            pdf.pages[i].rotate(ang, relative=True)
        out = t / f"{stem}_rotated.pdf"
        pdf.save(out)
        res.outs = job.deliver([out], src, out.stem, "pdf")
        with pikepdf.open(res.outs[0]) as chk:
            ok = all(int(chk.pages[i].obj.get("/Rotate", 0)) % 360 == (before[i] + ang) % 360 for i in sel)
        check_pdf(res.outs[0], res, expect=n)
        res.check("ok" if ok else "fail", f"{len(sel)} page(s) rotated {ang}° (lossless, content untouched)")
    elif tool == "optimize":
        out = t / f"{stem}_optimized.pdf"
        pdf.remove_unreferenced_resources()
        pdf.save(out, compress_streams=True, recompress_flate=True,
                 object_stream_mode=pikepdf.ObjectStreamMode.generate, linearize=True)
        res.outs = job.deliver([out], src, out.stem, "pdf")
        check_pdf(res.outs[0], res, expect=n)
        same = text_of(src) == text_of(res.outs[0])
        res.check("ok" if same else "warn", "text content identical" if same else "text extraction differs")
        _size_note(size0, res)
    elif tool == "compress":
        level = p.get("level", "ebook")
        out = t / f"{stem}_compressed.pdf"
        run(["gs", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.7", f"-dPDFSETTINGS=/{level}",
             "-dNOPAUSE", "-dQUIET", "-dBATCH", "-dDetectDuplicateImages=true",
             f"-sOutputFile={out}", src])
        res.outs = job.deliver([out], src, out.stem, "pdf")
        check_pdf(res.outs[0], res, expect=n)
        check_coverage(text_of(src), text_of(res.outs[0]), res)
        _size_note(size0, res)
    elif tool in ("ocr", "ocrtxt"):
        run(["pdftoppm", "-r", DPI, "-png", src, t / "p"])
        imgs = sorted(t.glob("p*.png"))
        lst = t / "list.txt"
        lst.write_text("\n".join(map(str, imgs)) + "\n")
        kind = "pdf" if tool == "ocr" else "txt"
        run(["tesseract", lst, t / f"{stem}_ocr", "-l", OCR_LANG, kind], timeout=3600)
        res.outs = job.deliver([t / f"{stem}_ocr.{kind}"], src, f"{stem}_ocr", kind)
        txt = text_of(res.outs[0])
        if kind == "pdf":
            check_pdf(res.outs[0], res, expect=n)
        nw = len((txt or "").split())
        res.check("ok" if nw else "warn", f"{nw} words recognised ({OCR_LANG})")
    elif tool == "lock":
        if not pw:
            raise MorphError("no password given")
        out = t / f"{stem}_locked.pdf"
        pdf.save(out, encryption=pikepdf.Encryption(owner=pw, user=pw, R=6))
        res.outs = job.deliver([out], src, out.stem, "pdf")
        try:
            pikepdf.open(res.outs[0]).close()
            res.check("fail", "opens without password!")
        except pikepdf.PasswordError:
            res.check("ok", "AES-256 encrypted: needs the password")
        check_pdf(res.outs[0], res, expect=n, password=pw)
    elif tool == "unlock":
        out = t / f"{stem}_unlocked.pdf"
        pdf.save(out)
        res.outs = job.deliver([out], src, out.stem, "pdf")
        check_pdf(res.outs[0], res, expect=n)
        res.check("ok", "password removed")
    elif tool == "repair":
        out = t / f"{stem}_repaired.pdf"
        pdf.save(out)
        res.outs = job.deliver([out], src, out.stem, "pdf")
        check_pdf(res.outs[0], res, expect=n)
    else:
        raise MorphError(f"unknown PDF tool {tool}")
    pdf.close()


def _size_note(before, res):
    after = res.outs[0].stat().st_size
    pct = 100 * (after - before) / max(before, 1)
    res.check("ok" if after < before else "info",
              f"size {human(before)} → {human(after)} ({pct:+.0f}%)" + ("" if after < before else " - already optimal"))


# ── merging ────────────────────────────────────────────────────────────────────
def to_pdfs(files, job, a4, res):
    """Convert every input to a PDF (best route per type). Returns [(pdf, title)]."""
    files = [Path(f) for f in files]
    out = {}
    office = collections.defaultdict(list)
    for f in files:
        c = cat(f)
        if c == "pdf":
            out[f] = f
        elif c == "image":
            out[f], _ = images_to_pdf([f], job, a4=a4, res=res)
        elif c == "svg":
            p = job.tmp() / (f.stem + ".pdf")
            render_svg(f, p, fmt="pdf")
            out[f] = p
        elif c == "tex":
            out[f] = tex_to_pdf(f, job)
        else:
            inp = md_to_html(f, job) if c == "md" else f
            office[(lo_spec(c, "pdf"), lo_infilter(f))].append((f, inp))
    for (spec, infilter), pairs in office.items():
        conv = lo_convert([p[1] for p in pairs], spec, job, infilter)
        for f, inp in pairs:
            out[f] = conv[inp][0]
    return [(out[f], f.name) for f in files]


def merge(files, kind, dst, job):
    import pikepdf
    files = [Path(f) for f in files]
    res = Result(files, f"merge:{kind}")
    try:
        tmp = job.tmp() / dst.name
        if kind in ("pdf", "pdf-a4"):
            parts = to_pdfs(files, job, kind == "pdf-a4", res)
            out, opened, expect = pikepdf.new(), [], 0
            with out.open_outline() as ol:
                for p, title in parts:
                    try:
                        s = pikepdf.open(p)
                    except pikepdf.PasswordError:
                        raise MorphError(f"{title} is password-protected - unlock it first")
                    opened.append(s)
                    ol.root.append(pikepdf.OutlineItem(title, len(out.pages)))
                    out.pages.extend(s.pages)
                    expect += len(s.pages)
            out.save(tmp)
            for s in opened:
                s.close()
            res.outs = [_place(tmp, dst)]
            check_pdf(res.outs[0], res, expect=expect)
            res.check("ok", f"{len(files)} files merged, one bookmark each")
            src_txt = "\n".join(text_of(p) or "" for p, _ in parts)
            check_coverage(src_txt, text_of(res.outs[0]), res)
        elif kind == "docx":
            from docx import Document
            from docxcompose.composer import Composer
            docx_in = []
            for f in files:
                if ext(f) == "docx":
                    docx_in.append(f)
                elif cat(f) == "md" and HAVE_PANDOC:
                    p = job.tmp() / (f.stem + ".docx")
                    run(["pandoc", "-f", "gfm", f, "-o", p], cwd=f.parent)
                    docx_in.append(p)
                else:
                    inp = md_to_html(f, job) if cat(f) == "md" else f
                    docx_in.append(lo_convert([inp], LO_OUT["docx"], job, lo_infilter(f))[inp][0])
            master = Document(str(docx_in[0]))
            comp = Composer(master)
            for d in docx_in[1:]:
                master.add_page_break()
                comp.append(Document(str(d)))
            comp.save(str(tmp))
            res.outs = [_place(tmp, dst)]
            check_container(res.outs[0], res)
            check_coverage("\n".join(text_of(d) or "" for d in docx_in), text_of(res.outs[0]), res)
        elif kind in ("vstack", "hstack"):
            run(["magick", *[f"{f}[0]" for f in files], "-auto-orient", "-background", "none",
                 "-gravity", "center", "-append" if kind == "vstack" else "+append", f"PNG:{tmp}"])
            res.outs = [_place(tmp, dst)]
            dims = [img_info(f)[:2] for f in files]
            w, h, _ = img_info(res.outs[0])
            ew = max(d[0] for d in dims) if kind == "vstack" else sum(d[0] for d in dims)
            eh = sum(d[1] for d in dims) if kind == "vstack" else max(d[1] for d in dims)
            res.check("ok" if (w, h) == (ew, eh) else "fail", f"{w}×{h} PNG (expected {ew}×{eh}), lossless")
        elif kind == "text":
            tmp.write_text("\n\n".join(f.read_text(errors="replace").rstrip("\n") for f in files) + "\n")
            res.outs = [_place(tmp, dst)]
            check_coverage("\n".join(f.read_text(errors="replace") for f in files), res.outs[0].read_text(), res)
        elif kind == "csv":
            lines, header = [], None
            for f in files:
                rows = f.read_text(errors="replace").splitlines()
                if not rows:
                    continue
                if header is None:
                    header = rows[0]
                    lines += rows
                else:
                    lines += rows[1:] if rows[0] == header else rows
            tmp.write_text("\n".join(lines) + "\n")
            res.outs = [_place(tmp, dst)]
            res.check("ok", f"{len(lines)} lines")
        elif kind in ("audio", "video"):
            lst = job.tmp() / "list.txt"
            lst.write_text("".join("file '" + str(f).replace("'", "'\\''") + "'\n" for f in files))
            run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                 "-i", lst, "-map", "0", "-c", "copy", tmp])
            res.outs = [_place(tmp, dst)]
            verify_av(files[0], res.outs[0], res, expect=sum(duration(f) or 0 for f in files))
        else:
            raise MorphError(f"unknown merge kind {kind}")
    except MorphError as ex:
        res.error = str(ex)
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as ex:
        res.error = f"{type(ex).__name__}: {ex}"
    return res


def _place(tmp, dst):
    dst = unique(Path(dst))
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(tmp, dst)
    return dst


def merge_ext(kind, files):
    return {"pdf": "pdf", "pdf-a4": "pdf", "docx": "docx", "vstack": "png", "hstack": "png",
            "csv": ext(files[0]), "text": Path(files[0]).suffix.lstrip(".") or "txt",
            "audio": Path(files[0]).suffix.lstrip("."), "video": Path(files[0]).suffix.lstrip(".")}[kind]


def merge_default(kind, files, job):
    d = job.dest_dir(files[0])
    return d / f"merged_{Path(files[0]).stem}.{merge_ext(kind, files)}"


# ── clipboard ──────────────────────────────────────────────────────────────────
IMG_MIMES = ["image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/tiff",
             "image/avif", "image/svg+xml", "image/x-bmp"]


def xclip_targets():
    try:
        r = sp.run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
                   capture_output=True, text=True, timeout=2)
        return r.stdout.split() if r.returncode == 0 else []
    except Exception:
        return []


def xclip_get(target):
    r = sp.run(["xclip", "-selection", "clipboard", "-t", target, "-o"], capture_output=True, timeout=5)
    return r.stdout if r.returncode == 0 else b""


def _uris(data):
    out = []
    for line in data.decode(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("file://"):
            p = Path(urllib.parse.unquote(urllib.parse.urlparse(line).path))
            if p.exists():
                out.append(p)
    return out


def _clip_files(targets):
    for t in ("x-special/gnome-copied-files", "text/uri-list"):
        if t in targets:
            fs = _uris(xclip_get(t))
            if fs:
                return fs
    return []


def _text_path(s):
    s = s.strip().strip("'\"")
    if s.startswith("file://"):
        s = urllib.parse.unquote(urllib.parse.urlparse(s).path)
    if s and "\n" not in s and len(s) < 4096:
        p = Path(os.path.expanduser(s))
        if p.is_absolute() and p.exists():
            return p
    return None


def clip_describe():
    t = xclip_targets()
    if not t:
        return None
    fs = _clip_files(t)
    if fs:
        return f"{len(fs)} files" if len(fs) > 1 else fs[0].name
    img = next((m for m in IMG_MIMES if m in t), None)
    if img:
        return f"image ({img.split('/')[1]})"
    if "text/html" in t:
        return "rich text (HTML)"
    if any(x in t for x in ("UTF8_STRING", "text/plain", "STRING")):
        s = xclip_get("UTF8_STRING").decode(errors="replace")
        p = _text_path(s)
        if p:
            return p.name
        s = " ".join(s.split())
        return f"text: {s[:40]}…" if len(s) > 40 else (f"text: {s}" if s else None)
    return None


def clip_get():
    """Turn clipboard contents into input file(s)."""
    t = xclip_targets()
    if not t:
        return []
    fs = _clip_files(t)
    if fs:
        return fs
    CLIP_IN.mkdir(parents=True, exist_ok=True)
    for old in CLIP_IN.iterdir():                     # keep the cache small
        if time.time() - old.stat().st_mtime > 7 * 86400:
            old.unlink(missing_ok=True)
    stamp = time.strftime("clipboard_%Y-%m-%d_%H-%M-%S")
    img = next((m for m in IMG_MIMES if m in t), None)
    if img:
        data = xclip_get(img)
        e = {"image/jpeg": "jpg", "image/svg+xml": "svg", "image/x-bmp": "bmp"}.get(img, img.split("/")[1])
        p = CLIP_IN / f"{stamp}.{e}"
        p.write_bytes(data)
        return [p] if data else []
    plain = xclip_get("UTF8_STRING").decode(errors="replace") if any(
        x in t for x in ("UTF8_STRING", "text/plain", "STRING")) else ""
    path = _text_path(plain)
    if path:
        return [path]
    if "text/html" in t:
        h = xclip_get("text/html").decode(errors="replace").lstrip("﻿")
        if h.strip():
            p = CLIP_IN / f"{stamp}.html"
            if "<html" not in h.lower():
                h = f'<!doctype html><html><head><meta charset="utf-8"></head><body>{h}</body></html>'
            p.write_text(h)
            return [p]
    if plain.strip():
        p = CLIP_IN / f"{stamp}.txt"
        p.write_text(plain)
        return [p]
    return []


def clip_put(paths):
    """Put results on the clipboard as files (+ image data for a single image)."""
    paths = [str(Path(p).resolve()) for p in paths]
    try:
        proc = sp.Popen(["/usr/bin/python3", str(SCRIPT), "--_serve-clip", *paths], start_new_session=True,
                        stdout=sp.PIPE, stderr=sp.DEVNULL, stdin=sp.DEVNULL)
        ready = [False]

        def wait():                       # block until it really owns the clipboard
            ready[0] = proc.stdout.readline().strip() == b"ready"
        t = threading.Thread(target=wait, daemon=True)
        t.start()
        t.join(5)
        if not ready[0]:
            raise MorphError("clipboard helper did not start")
    except Exception:
        uris = "\n".join(Path(p).as_uri() for p in paths)
        sp.Popen(["xclip", "-selection", "clipboard", "-t", "text/uri-list"], stdin=sp.PIPE,
                 start_new_session=True).communicate(uris.encode())


def serve_clip(paths):
    """GTK4 clipboard owner advertising several targets at once. Exits when replaced."""
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk
    Gtk.init()
    cb = Gdk.Display.get_default().get_clipboard()
    uris = [Path(p).as_uri() for p in paths]
    provs = []

    def add(mime, data):
        provs.append(Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(data)))

    mimes = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
             "bmp": "image/bmp", "svg": "image/svg+xml", "tiff": "image/tiff", "avif": "image/avif"}
    if len(paths) == 1 and ext(paths[0]) in mimes:
        raw = Path(paths[0]).read_bytes()
        add(mimes[ext(paths[0])], raw)
        if ext(paths[0]) != "png":
            try:
                tex = Gdk.Texture.new_from_filename(paths[0])
                add("image/png", tex.save_to_png_bytes().get_data())
            except Exception:
                pass
    add("x-special/gnome-copied-files", ("copy\n" + "\n".join(uris)).encode())
    add("text/uri-list", ("\r\n".join(uris) + "\r\n").encode())
    add("text/plain;charset=utf-8", "\n".join(paths).encode())
    add("text/plain", "\n".join(paths).encode())
    cb.set_content(Gdk.ContentProvider.new_union(provs))
    loop = GLib.MainLoop()
    ctx = GLib.MainContext.default()
    for _ in range(50):                    # let GDK actually claim the X selection
        while ctx.pending():
            ctx.iteration(False)
        if cb.is_local():
            break
        time.sleep(0.01)
    try:
        sys.stdout.write("ready\n")
        sys.stdout.flush()
        sys.stdout.close()
    except OSError:
        pass
    cb.connect("changed", lambda *_: (not cb.is_local()) and loop.quit())
    GLib.timeout_add_seconds(6 * 3600, loop.quit)
    loop.run()


# ── history (frecency) & candidate files ──────────────────────────────────────
def hist_load():
    try:
        return json.loads(HIST.read_text())
    except Exception:
        return {}


def hist_add(paths):
    d = hist_load()
    now = time.time()
    for p in paths:
        p = Path(p)
        if is_clip(p) or not p.exists():
            continue
        s = str(p.resolve())
        c, _ = d.get(s, [0, 0])
        d[s] = [c + 1, now]
    if len(d) > 600:
        d = dict(sorted(d.items(), key=lambda kv: -_frecency(*kv[1]))[:500])
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = HIST.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    tmp.replace(HIST)


def _frecency(count, last):
    age = time.time() - last
    w = 4 if age < 3600 else 2 if age < 86400 else 0.5 if age < 604800 else 0.25
    return count * w


def hist_ranked():
    d = hist_load()
    for s, (c, t) in sorted(d.items(), key=lambda kv: -_frecency(*kv[1])):
        p = Path(s)
        if p.is_file():
            yield p


def recent_xbel():
    f = HOME / ".local/share/recently-used.xbel"
    try:
        import xml.etree.ElementTree as ET
        items = []
        for b in ET.parse(f).getroot().iter("bookmark"):
            href = b.get("href", "")
            if href.startswith("file://"):
                items.append((b.get("modified", ""), Path(urllib.parse.unquote(href[7:]))))
        for _, p in sorted(items, reverse=True)[:200]:
            if cat(p) and p.is_file():
                yield p
    except Exception:
        return


def zoxide_dirs():
    try:
        out = sp.run(["zoxide", "query", "-l"], capture_output=True, text=True, timeout=3).stdout
        return [Path(l) for l in out.splitlines() if l.strip()]
    except Exception:
        return []


def fd_files(root, depth=None):
    cmd = ["fd", "-t", "f", "-a", "--color", "never"]
    for e in FD_EXT:
        cmd += ["-e", e]
    for x in FD_EXCLUDE:
        cmd += ["-E", x]
    if depth:
        cmd += ["-d", str(depth)]
    cmd += [".", str(root)]
    p = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True)
    try:
        for line in p.stdout:
            yield Path(line.rstrip("\n"))
    finally:
        p.kill()
        p.wait()


def file_row(p):
    return (p, p.name, short(p.parent), ICON.get(cat(p), "text-x-generic"))


def candidate_rows(scope=None):
    seen = set()

    def fresh(p):
        k = str(p)
        if k in seen or not cat(p):
            return False
        seen.add(k)
        return True

    if scope:
        yield ("@up", "..", short(scope.parent), "go-up")
        files = sorted(fd_files(scope, depth=4), key=lambda p: (len(p.relative_to(scope).parts),
                                                                 -_mtime(p)))
        for p in files:
            if fresh(p):
                yield file_row(p)
        return
    desc = clip_describe()
    if desc:
        yield ("@clip", f"⎘  Clipboard - {desc}", "paste & convert", "edit-paste")
    for src in (hist_ranked(), recent_xbel()):
        for p in src:
            if fresh(p):
                yield file_row(p)
    for d in zoxide_dirs()[:25]:
        if d == HOME or not d.is_dir():
            continue
        for p in sorted(fd_files(d, depth=1), key=lambda p: -_mtime(p)):
            if fresh(p):
                yield file_row(p)
    for p in fd_files(HOME):
        if fresh(p):
            yield file_row(p)


def _mtime(p):
    try:
        return p.stat().st_mtime
    except OSError:
        return 0


# ── pickers: rofi / fzf / scripted ────────────────────────────────────────────
KEYS = {  # name: (rofi, fzf)
    "zoxide": ("Alt+z", "alt-z"), "back": ("Alt+h,Control+h", "alt-h"),
    "down": ("Alt+j", "alt-j"), "up": ("Alt+k", "alt-k"),
    "reverse": ("Alt+r", "alt-r"), "sort": ("Alt+s", "alt-s"),
}
ROFI_KB = ["-kb-remove-to-eol", "", "-kb-remove-to-sol", "", "-kb-mode-complete", "",
           "-kb-remove-char-forward", "Delete", "-kb-remove-char-back", "BackSpace,Shift+BackSpace",
           "-kb-element-next", "", "-kb-element-prev", "",
           "-kb-accept-entry", "Return,KP_Enter,Control+m,Control+l",
           "-kb-row-down", "Down,Control+j,Control+n", "-kb-row-up", "Up,Control+k,Control+p",
           "-kb-page-next", "Page_Down,Control+d", "-kb-page-prev", "Page_Up,Control+u",
           "-kb-accept-alt", "Shift+Return,Tab"]


@dataclass
class Pick:
    key: str = None            # None = accepted, "cancel", or a KEYS name
    items: list = field(default_factory=list)
    text: str = ""


def _feed(proc, rows, payloads, fmt):
    last = 0.0
    try:
        for row in rows:
            payloads.append(row[0])
            proc.stdin.write(fmt(len(payloads) - 1, row).encode())
            now = time.monotonic()
            if len(payloads) < 60 or now - last > 0.05:
                proc.stdin.flush()
                last = now
        proc.stdin.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        if hasattr(rows, "close"):
            rows.close()


class RofiCrash(Exception):
    pass


class RofiUI:
    name = "rofi"
    tty = False

    def _base(self, prompt, lines):
        cmd = ["rofi", "-dmenu", "-i", "-p", prompt]
        if ROFI_THEME and ROFI_THEME.exists():
            cmd += ["-theme", str(ROFI_THEME)]
        cmd += ["-theme-str", f"window {{width: 62%;}} listview {{columns: 1; lines: {lines};}} "
                              f"element-icon {{size: 1.4em;}}"]
        return cmd + ROFI_KB

    def pick(self, rows, prompt, multi=False, mesg=None, keys=(), selected=0, preview=False):
        rows, seen = iter(rows), []

        def recorded():
            for row in rows:
                seen.append(row)
                yield row
        try:
            return self._pick(recorded(), prompt, multi, mesg, keys, selected)
        except RofiCrash:                       # rofi 2.0 occasionally segfaults: reopen once
            return self._pick(itertools.chain(seen, rows), prompt, multi, mesg, keys, selected)

    def _pick(self, rows, prompt, multi, mesg, keys, selected):
        cmd = self._base(prompt, 12) + ["-format", "i f", "-matching", "fuzzy", "-sort",
                                        "-sorting-method", "fzf", "-show-icons", "-selected-row", str(selected)]
        if multi:
            cmd.append("-multi-select")
        if mesg:
            cmd += ["-mesg", html.escape(mesg, quote=False)]
        for n, k in enumerate(keys, 1):
            cmd += [f"-kb-custom-{n}", KEYS[k][0]]
        proc = sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE)
        payloads = []

        def fmt(i, row):
            _, main, dim, icon = row
            line = f"{main}    {dim}" if dim else main
            return line.replace("\n", " ") + (f"\0icon\x1f{icon}" if icon else "") + "\n"

        threading.Thread(target=_feed, args=(proc, rows, payloads, fmt), daemon=True).start()
        out = proc.stdout.read().decode(errors="replace")
        err = proc.stderr.read().decode(errors="replace")
        rc = proc.wait()
        if rc == 1:
            return Pick("cancel")
        if rc < 0 and not out:
            raise RofiCrash(rc)
        if rc not in (0,) and not 10 <= rc < 10 + len(keys):
            raise MorphError(f"rofi exited {rc}: {err.strip()[:300]}")
        pick = Pick(None if rc == 0 else keys[rc - 10])
        for line in out.splitlines():
            i, _, f = line.partition(" ")
            pick.text = f
            if i.lstrip("-").isdigit() and 0 <= int(i) < len(payloads):
                pick.items.append(payloads[int(i)])
        return pick

    def ask(self, prompt, default="", password=False, mesg=None):
        cmd = self._base(prompt, 0) + ["-format", "f", "-theme-str", "listview {enabled: false;}"]
        if default:
            cmd += ["-filter", default]
        if password:
            cmd.append("-password")
        if mesg:
            cmd += ["-mesg", html.escape(mesg, quote=False)]
        r = sp.run(cmd, input="", capture_output=True, text=True)
        return None if r.returncode != 0 else r.stdout.strip()


class FzfUI:
    name = "fzf"
    tty = True

    def pick(self, rows, prompt, multi=False, mesg=None, keys=(), selected=0, preview=False):
        binds = "ctrl-d:half-page-down,ctrl-u:half-page-up,ctrl-l:accept,ctrl-j:down,ctrl-k:up"
        cmd = ["fzf", "--ansi", "--layout=reverse", "--height=100%", "--border=rounded",
               "--prompt", f"{prompt} ❯ ", "--delimiter", "\t", "--with-nth", "2",
               "--print-query", "--bind", binds, "--info=inline-right", "--pointer", "▶",
               "--marker", "✚ "]
        if keys:
            cmd += ["--expect", ",".join(KEYS[k][1] for k in keys)]
        if multi:
            cmd += ["--multi"]
        if selected:
            cmd += ["--bind", f"load:pos({selected + 1})"]
        hints = [mesg] if mesg else []
        if keys:
            hints.append("  ".join(f"{KEYS[k][1]}:{k}" for k in keys) + ("  tab:select" if multi else ""))
        if hints:
            cmd += ["--header", "\n".join(hints)]
        if preview:
            cmd += ["--preview", f"{shlex.quote(sys.executable)} {shlex.quote(str(SCRIPT))} --_preview {{3}}",
                    "--preview-window", "right,45%,border-left"]
        proc = sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE)
        payloads = []

        def fmt(i, row):
            payload, main, dim, _ = row
            d = f"  \x1b[2m{dim}\x1b[0m" if dim else ""
            return f"{i}\t{main}{d}\t{payload if isinstance(payload, Path) else ''}\n"

        threading.Thread(target=_feed, args=(proc, rows, payloads, fmt), daemon=True).start()
        out = proc.stdout.read().decode(errors="replace")
        rc = proc.wait()
        if rc in (2, 130):
            return Pick("cancel")
        lines = out.split("\n")
        pick = Pick(text=lines[0] if lines else "")
        rest = lines[1:]
        if keys:
            k = rest[0] if rest else ""
            rest = rest[1:]
            pick.key = next((n for n in keys if KEYS[n][1] == k), None)
        for line in rest:
            i = line.split("\t", 1)[0]
            if i.isdigit() and int(i) < len(payloads):
                pick.items.append(payloads[int(i)])
        if rc == 1 and not pick.items and not pick.text:
            return Pick("cancel")
        return pick

    def ask(self, prompt, default="", password=False, mesg=None):
        if password:
            import getpass
            try:
                return getpass.getpass(f"{prompt}: ")
            except (EOFError, KeyboardInterrupt):
                return None
        cmd = ["fzf", "--layout=reverse", "--height=6", "--border=rounded", "--prompt", f"{prompt} ❯ ",
               "--print-query", "--query", default, "--no-info", "--bind", "enter:print-query"]
        if mesg:
            cmd += ["--header", mesg]
        r = sp.run(cmd, input="", stdout=sp.PIPE, text=True)
        return None if r.returncode in (2, 130) else r.stdout.split("\n")[0].strip()


class ScriptUI:
    """Non-interactive UI for tests: answers come from $MORPH_SCRIPT (JSON list)."""
    name = "script"
    tty = True

    def __init__(self, answers):
        self.answers = list(answers)
        self.log = []

    def _next(self):
        if not self.answers:
            raise MorphError("script UI ran out of answers")
        return self.answers.pop(0)

    def pick(self, rows, prompt, multi=False, mesg=None, keys=(), selected=0, preview=False):
        a = self._next()
        rows = list(rows) if not a.get("first") else [r for _, r in zip(range(a["first"]), rows)]
        self.log.append((prompt, [r[1] for r in rows]))
        if a.get("cancel"):
            return Pick("cancel")
        if a.get("key"):
            return Pick(a["key"], [rows[a.get("index", 0)][0]] if rows else [])
        want = a.get("pick", [])
        want = [want] if isinstance(want, str) else want
        items = []
        for w in want:
            hit = next((r[0] for r in rows if w in f"{r[1]} {r[2]}"), None)
            if hit is None:
                raise MorphError(f"script: no row matching {w!r} in {prompt!r}")
            items.append(hit)
        return Pick(None, items, a.get("text", ""))

    def ask(self, prompt, default="", password=False, mesg=None):
        a = self._next()
        self.log.append((prompt, default))
        return None if a.get("cancel") else a.get("text", default)


def make_ui(mode=None):
    mode = mode or os.environ.get("MORPH_UI")
    if mode == "script":
        return ScriptUI(json.loads(os.environ.get("MORPH_SCRIPT", "[]")))
    if mode == "fzf" or (mode is None and sys.stdin.isatty() and sys.stdout.isatty()):
        return FzfUI()
    return RofiUI()


# ── notifications & reporting ─────────────────────────────────────────────────
def notify(title, body="", urgency="normal", files=(), replace=None, timeout=None):
    if QUIET or not shutil.which("notify-send"):
        return None
    args = ["notify-send", "-a", "morph", "-u", urgency, "-i",
            "dialog-error" if urgency == "critical" else "document-export"]
    if replace:
        args += ["-r", str(replace)]
    if timeout is not None:
        args += ["-t", str(timeout)]
    if files:
        f = str(files[0])
        d = str(Path(f).parent)
        script = ('a=$(notify-send "$@" -A open=Open -A folder="Show in folder"); case "$a" in '
                  'open) xdg-open "$MORPH_F";; folder) xdg-open "$MORPH_D";; esac')
        sp.Popen(["sh", "-c", script, "sh", *args[1:], title, body],
                 env={**os.environ, "MORPH_F": f, "MORPH_D": d}, start_new_session=True,
                 stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        return None
    r = sp.run(args + ["-p", title, body], capture_output=True, text=True)
    return r.stdout.strip() or None


C = {"ok": "\x1b[32m✓\x1b[0m", "warn": "\x1b[33m⚠\x1b[0m", "fail": "\x1b[31m✗\x1b[0m", "info": "\x1b[36m·\x1b[0m"}


def print_result(r):
    srcs = ", ".join(Path(s).name for s in r.srcs[:4]) + (" …" if len(r.srcs) > 4 else "")
    if r.error:
        print(f"{C['fail']} {srcs}: \x1b[31m{r.error}\x1b[0m")
        return
    outs = r.outs
    where = short(outs[0].parent)
    names = ", ".join(o.name for o in outs[:3]) + (f" … (+{len(outs) - 3})" if len(outs) > 3 else "")
    print(f"{C['ok'] if r.ok else C['warn']} {srcs} → \x1b[1m{names}\x1b[0m  \x1b[2m{where}\x1b[0m")
    for lvl, msg in r.checks:
        print(f"    {C[lvl]} {msg}")


def report(ui, results, label, to_clip=False, progress_id=None):
    global RAN
    RAN = True
    outs = [o for r in results for o in r.outs]
    to_clip = bool((to_clip or CLIP_RESULT) and outs)
    hist_add([s for r in results for s in r.srcs] + outs)
    if ui is None or ui.tty:
        for r in results:
            print_result(r)
    good = [r for r in results if r.ok]
    bad = [r for r in results if not r.ok]
    if to_clip:
        clip_put(outs if len(outs) <= 50 else outs[:50])
        if ui is None or ui.tty:
            print("\x1b[2m⎘ copied to clipboard\x1b[0m")
    if bad:
        body = "\n".join(f"✗ {', '.join(Path(s).name for s in r.srcs[:2])}: "
                         f"{r.error or next((m for l, m in r.checks if l == 'fail'), 'failed')}"
                         for r in bad[:4])
        if good:
            body = f"✓ {len(good)} ok\n" + body
        notify(f"morph: {label} - {len(bad)} failed", body, "critical", files=outs[:1], replace=progress_id)
    else:
        first = good[0]
        name = first.outs[0].name if len(outs) == 1 else f"{len(outs)} files in {short(outs[0].parent)}"
        checks = [m for r in good[:1] for l, m in r.checks if l in ("ok", "warn")][:3]
        body = name + "\n" + "\n".join(f"✓ {c}" for c in checks)
        if to_clip:
            body += "\n⎘ copied to clipboard"
        notify(f"morph: {label} ✓", body, files=outs[:1], replace=progress_id)
    return not bad


# ── preview (fzf) ──────────────────────────────────────────────────────────────
def preview(path):
    """fzf preview pane. Real images in kitty (graphics protocol), sixel/symbols elsewhere.
    Per-type renderers inspired by github.com/semi710/fzf-preview; thumbnails are cached."""
    p = Path(path).expanduser() if path else None
    if not p or not (p.exists() or p.is_symlink()):
        return
    cols = int(os.environ.get("FZF_PREVIEW_COLUMNS", 60))
    lines = int(os.environ.get("FZF_PREVIEW_LINES", 30))
    out = sys.stdout
    dim = lambda s: print(f"\x1b[2m{s}\x1b[0m")
    try:
        st = p.stat()
    except OSError:
        print(f"\x1b[1m{p.name}\x1b[0m\n\x1b[31mbroken symlink → {os.readlink(p)}\x1b[0m")
        return
    print(f"\x1b[1m{p.name}\x1b[0m")
    meta = f"{human(st.st_size)} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}"
    if p.is_symlink():
        meta += f" · → {short(Path(os.readlink(p)))}"
    if p.is_dir():
        dim(meta)
        out.flush()
        sp.run(["eza", "-T", "-L", "2", "--color=always", "--icons=always", "--group-directories-first",
                str(p)] if shutil.which("eza") else ["ls", "-la", str(p)], stderr=sp.DEVNULL)
        return
    dim(meta)
    c = cat(p)
    e = ext(p)
    used = 2
    try:
        if c in ("image", "svg"):
            info = []
            if c == "image":
                w, h, z = img_info(p)
                fr = img_frames(p)
                info.append(f"{w}×{h} · {z}-bit" + (f" · {fr} frames" if fr > 1 else ""))
                exif = _exif_line(p)
                if exif:
                    info.append(exif)
            _show_image(_thumb(p, c), cols, lines - used - len(info))   # cached, auto-oriented, small
            for s in info:
                dim(s)
        elif c == "pdf":
            pinfo = run(["pdfinfo", p])
            info = []
            for k in ("Pages", "Page size", "Title", "Encrypted"):
                m = re.search(rf"^{k}:\s*(.*)$", pinfo, re.M)
                if m and m.group(1).strip() and m.group(1).strip() != "no":
                    info.append(f"{k}: {m.group(1).strip()}")
            _show_image(_thumb(p, "pdf"), cols, lines - used - len(info))
            for s in info:
                dim(s)
        elif c == "video":
            j, v, a = probe(p)
            info = [_av_line(j, v, a)]
            th = _thumb(p, "video")
            if th:
                _show_image(th, cols, lines - used - 1)
            for s in info:
                dim(s)
        elif c == "audio":
            j, v, a = probe(p)
            dim(_av_line(j, v, a))
            tags = {k.lower(): val for k, val in (j["format"].get("tags") or {}).items()}
            for k in ("title", "artist", "album", "date", "genre"):
                if tags.get(k):
                    print(f"{k:>7}: {tags[k]}")
        elif e in ("odt", "ods", "odp", "odg") and _odf_thumb(p):
            _show_image(_odf_thumb(p), cols, max(lines - used - 8, 6))
            print((text_of(p) or "")[:1500])
        elif c == "md" and shutil.which("glow"):
            out.flush()
            sp.run(["glow", "--style=dark", "-w", str(cols), str(p)], stderr=sp.DEVNULL)
        elif c == "web" and shutil.which("w3m"):
            out.flush()
            sp.run(["w3m", "-T", "text/html", "-cols", str(cols), "-dump", str(p)], stderr=sp.DEVNULL)
        elif c in ("tex",) or e in ("txt", "csv", "tsv", "json", "log") or (c is None and _is_text(p)):
            _show_text(p, lines)
        elif c in ("writer", "calc", "impress", "web", "md"):
            print((text_of(p) or "(no text in this document)")[:4000])
        elif e in ARCHIVES:
            out.flush()
            r = sp.run(["bsdtar", "-tvf", str(p)], capture_output=True, text=True)
            print("\n".join(r.stdout.splitlines()[:lines]) or r.stderr.strip())
        else:
            dim(sp.run(["file", "-b", str(p)], capture_output=True, text=True).stdout.strip())
    except Exception as ex:
        print(f"\x1b[33m(preview failed: {str(ex)[:200]})\x1b[0m")


ARCHIVES = {"zip", "tar", "gz", "tgz", "bz2", "xz", "txz", "zst", "7z", "rar", "iso", "cpio", "jar", "apk", "deb", "rpm"}
THUMBS = CACHE / "thumbs"


def _in_kitty():
    return os.environ.get("TERM") == "xterm-kitty" or bool(os.environ.get("KITTY_WINDOW_ID"))


def _show_image(img, cols, rows):
    if not img:
        return
    rows = max(rows - 1, 4)                 # keep one spare line so the pane never scrolls
    sys.stdout.flush()
    if _in_kitty() and shutil.which("kitten"):
        # unicode placeholders make the image behave like text inside fzf's preview pane
        r = sp.run(["kitten", "icat", "--clear", "--transfer-mode=memory", "--unicode-placeholder",
                    "--stdin=no", f"--place={cols}x{rows}@0x0", str(img)], capture_output=True)
        data = r.stdout.rstrip(b"\n")
        sys.stdout.buffer.write(data + b"\x1b[m\n")
        sys.stdout.flush()
    else:
        fmt = os.environ.get("MORPH_PREVIEW_IMAGE", "auto")     # auto | sixel | symbols | kitty
        sp.run(["chafa", "--animate=off", "-f", fmt, "-s", f"{cols}x{rows}", str(img)], stderr=sp.DEVNULL)


def _thumb(p, kind):
    """Cached PNG thumbnail for formats the terminal can't draw directly (PDF page 1, video frame, HEIC…)."""
    st = p.stat()
    key = hashlib.sha256(f"{p.resolve()}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()[:32]
    out = THUMBS / f"{key}.png"
    if out.exists():
        return out
    THUMBS.mkdir(parents=True, exist_ok=True)
    tmp = THUMBS / f"{key}.{os.getpid()}.tmp.png"
    try:
        if kind == "pdf":
            run(["pdftocairo", "-png", "-singlefile", "-f", "1", "-l", "1", "-scale-to", "1000", p, tmp.with_suffix("")])
        elif kind == "video":
            j, v, _ = probe(p)
            if not v:
                return None
            at = float(j["format"].get("duration", 0) or 0) * 0.1
            run(["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", p, "-frames:v", "1",
                 "-vf", "scale='min(1000,iw)':-2", tmp])
        elif kind == "svg":
            run(["rsvg-convert", "-w", "1000", "-a", "-o", tmp, p])
        else:
            run(["magick", f"{p}[0]", "-auto-orient", "-resize", "1000x1000>", f"PNG:{tmp}"])
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    _prune_thumbs()
    return out


def _prune_thumbs(keep=400):
    fs = sorted(THUMBS.glob("*.png"), key=lambda f: f.stat().st_mtime)
    for f in fs[:-keep]:
        f.unlink(missing_ok=True)


def _odf_thumb(p):
    out = THUMBS / (hashlib.sha256(f"{p.resolve()}|{p.stat().st_mtime_ns}".encode()).hexdigest()[:32] + ".odf.png")
    if out.exists():
        return out
    try:
        with zipfile.ZipFile(p) as z:
            data = z.read("Thumbnails/thumbnail.png")
    except (KeyError, zipfile.BadZipFile, OSError):
        return None
    THUMBS.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def _exif_line(p):
    r = sp.run(["magick", "identify", "-format", "%[EXIF:Model]|%[EXIF:DateTimeOriginal]", f"{p}[0]"],
               capture_output=True, text=True)
    parts = [s.strip() for s in r.stdout.split("|") if s.strip()]
    return " · ".join(parts)


def _av_line(j, v, a):
    d = float(j["format"].get("duration", 0) or 0)
    bits = [f"{int(d // 60)}:{d % 60:04.1f}"]
    if v:
        bits.append(f"{v['codec_name']} {v.get('width')}×{v.get('height')}")
        fr = v.get("avg_frame_rate", "0/1")
        try:
            n, dd = map(float, fr.split("/"))
            if dd:
                bits.append(f"{n / dd:.3g} fps")
        except ValueError:
            pass
    if a:
        bits.append(f"{a['codec_name']} {int(a.get('sample_rate', 0)) // 1000} kHz {a.get('channels')}ch")
    return " · ".join(bits)


def _is_text(p):
    try:
        return b"\0" not in p.open("rb").read(2048)
    except OSError:
        return False


def _show_text(p, lines):
    sys.stdout.flush()
    if ext(p) == "json" and shutil.which("jq"):
        r = sp.run(["jq", "-C", ".", str(p)], capture_output=True, text=True)
        if r.returncode == 0:
            print("\n".join(r.stdout.splitlines()[:lines]))
            return
    if shutil.which("bat"):
        sp.run(["bat", "-p", "--color=always", f"--line-range=:{lines}", str(p)], stderr=sp.DEVNULL)
    else:
        print("\n".join(p.read_text(errors="replace").splitlines()[:lines]))


# ── interactive flow ──────────────────────────────────────────────────────────
BACK = object()


def pick_dir(ui):
    rows = ((d, short(d), "", "folder") for d in zoxide_dirs() if d.is_dir())
    pk = ui.pick(rows, "zoxide", mesg="Jump to a directory (type a path to go anywhere)", keys=("back",),
                 preview=True)
    if pk.key == "cancel":
        return None
    if pk.key == "back":
        return BACK
    if pk.items:
        return pk.items[0]
    if pk.text:
        p = Path(os.path.expanduser(pk.text.strip()))
        if p.is_dir():
            return p
        hit = sp.run(["zoxide", "query", *pk.text.split()], capture_output=True, text=True).stdout.strip()
        if hit:
            return Path(hit)
    return BACK


def pick_files(ui):
    scope = None
    while True:
        mesg = ("Tab: select several · Alt+z: zoxide dir · Enter: continue" if ui.name == "rofi"
                else None)
        pk = ui.pick(candidate_rows(scope), short(scope) if scope else "morph", multi=True,
                     mesg=mesg, keys=("zoxide", "back"), preview=True)
        if pk.key == "cancel":
            return None
        if pk.key == "zoxide":
            d = pick_dir(ui)
            if d is None:
                return None
            if d is not BACK:
                scope = d
            continue
        if pk.key == "back":
            if scope:
                scope = None
                continue
            return None
        if "@up" in pk.items:
            scope = scope.parent
            continue
        if "@clip" in pk.items:
            fs = clip_get()
            if not fs:
                notify("morph", "Clipboard has no file, image or text", "critical")
                continue
            return fs
        if pk.items:
            return [Path(p) for p in pk.items]
        if pk.text:
            p = Path(os.path.expanduser(pk.text.strip()))
            if not p.is_absolute() and scope:
                p = scope / p
            if p.is_dir():
                scope = p
                continue
            if p.is_file():
                return [p]
        return None


def order_files(ui, files):
    files = list(files)
    sel = 0
    while True:
        rows = [(i, f"{i + 1}. {f.name}", short(f.parent), ICON.get(cat(f), "text-x-generic"))
                for i, f in enumerate(files)]
        pk = ui.pick(rows, "order", keys=("down", "up", "reverse", "sort", "back"), selected=sel,
                     mesg="Merge order · Alt+j/Alt+k move · Alt+r reverse · Alt+s sort by name · Enter: merge")
        if pk.key in ("cancel", "back"):
            return None if pk.key == "cancel" else BACK
        i = pk.items[0] if pk.items else 0
        if pk.key == "down" and i < len(files) - 1:
            files[i], files[i + 1] = files[i + 1], files[i]
            sel = i + 1
        elif pk.key == "up" and i > 0:
            files[i], files[i - 1] = files[i - 1], files[i]
            sel = i - 1
        elif pk.key == "reverse":
            files.reverse()
        elif pk.key == "sort":
            files.sort(key=lambda f: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", f.name)])
        elif pk.key is None:
            return files
        else:
            sel = i


def describe(files):
    if len(files) == 1:
        f = files[0]
        extra = ""
        try:
            if cat(f) == "pdf":
                extra = f" · {pdf_npages(f)} pages"
        except Exception:
            extra = " · encrypted?"
        return f"{f.name} · {human(f.stat().st_size)}{extra}"
    exts = collections.Counter(ext(f).upper() for f in files)
    return f"{len(files)} files: " + ", ".join(f"{n} {e}" for e, n in exts.most_common())


def gather_params(ui, files, act):
    p = {}
    if act in ("tool:pages", "tool:remove"):
        n = pdf_npages(files[0])
        v = ui.ask("pages", mesg=f"{n} pages · e.g. 1-3,5  ·  8-  ·  odd  ·  even  ·  5-1 (reversed)  ·  order is kept")
        if v is None:
            return None
        p["pages"] = v
    elif act == "tool:rotate":
        rows = [(90, "↻ 90° clockwise", "", "object-rotate-right"),
                (180, "↕ 180°", "", "object-flip-vertical"),
                (270, "↺ 90° counter-clockwise", "", "object-rotate-left")]
        pk = ui.pick(rows, "rotate")
        if pk.key or not pk.items:
            return None
        p["angle"] = pk.items[0]
        v = ui.ask("pages", default="all", mesg="Which pages? all · 1-3,5 · odd · even")
        if v is None:
            return None
        p["pages"] = v
    elif act == "tool:compress":
        rows = [("ebook", "Balanced - 150 dpi images", "recommended", "document-save"),
                ("printer", "High quality - 300 dpi images", "", "printer"),
                ("screen", "Smallest - 72 dpi images", "", "video-display")]
        pk = ui.pick(rows, "compress")
        if pk.key or not pk.items:
            return None
        p["level"] = pk.items[0]
    elif act in ("tool:lock", "tool:unlock"):
        v = ui.ask("password", password=True, mesg="PDF password")
        if not v:
            return None
        p["password"] = v
    elif act.startswith("merge:"):
        kind = act.split(":", 1)[1]
        job = Job()
        default = merge_default(kind, files, job)
        job.close()
        v = ui.ask("save as", default=short(default), mesg="Merged file name (directory kept unless you type a path)")
        if v is None:
            return None
        v = os.path.expanduser(v.strip() or str(default))
        out = Path(v) if "/" in v else default.parent / v
        if out.suffix.lower().lstrip(".") != merge_ext(kind, files):
            out = out.with_name(out.name + "." + merge_ext(kind, files))
        p["out"] = out
    return p


def execute(files, act, params, outdir=None):
    job = Job(outdir=outdir, params=params)
    try:
        if act.startswith("merge:"):
            kind = act.split(":", 1)[1]
            dst = Path(params.get("out") or merge_default(kind, files, job))
            return [merge(files, kind, dst, job)]
        return run_convert(files, act, job)
    finally:
        job.close()


def action_label(act, files):
    for tid, label, _ in (multi_actions(files) if len(files) > 1 else targets(files[0])):
        if tid == act:
            return label.lstrip("→⊕⚙ ")
    return act


def interactive(ui, files=None, clip=False):
    from_clip = clip
    while True:
        if clip and not files:
            files = clip_get()
            if not files:
                notify("morph", "Clipboard has no file, image or text to convert", "critical")
                if ui.tty:
                    print("clipboard is empty / unsupported")
                return 1
        if not files:
            files = pick_files(ui)
            if not files:
                return 0
            from_clip = any(is_clip(f) for f in files)
        files = [Path(f).resolve() for f in files]
        unknown = [f.name for f in files if not cat(f)]
        if unknown:
            notify("morph", f"Unsupported file type: {', '.join(unknown)}", "critical")
            files = None
            clip = False
            continue
        acts = multi_actions(files) if len(files) > 1 else targets(files[0])
        if not acts:
            notify("morph", "Nothing in common to do with these files", "critical")
            files = None
            continue
        rows = [(tid, label if label[0] in "→⊕⚙" else f"→ {label}", note, None) for tid, label, note in acts]
        pk = ui.pick(rows, "to", mesg=describe(files), keys=("back",))
        if pk.key == "cancel":
            return 0
        if pk.key == "back" or not pk.items:
            files, clip = None, False
            continue
        act = pk.items[0]
        if act.startswith("merge:") and len(files) > 1:
            ordered = order_files(ui, files)
            if ordered is None:
                return 0
            if ordered is BACK:
                continue
            files = ordered
        params = gather_params(ui, files, act)
        if params is None:
            continue
        label = action_label(act, files)
        pid = notify("morph", f"Working: {label}…", timeout=0) if not ui.tty else None
        if ui.tty:
            print(f"\x1b[2m… {label}\x1b[0m", flush=True)
        results = execute(files, act, params)
        ok = report(ui, results, label, to_clip=from_clip, progress_id=pid)
        return 0 if ok else 1


# ── CLI ────────────────────────────────────────────────────────────────────────
def cli_inputs(items):
    out = []
    for it in items:
        if it == "clip":
            fs = clip_get()
            if not fs:
                raise MorphError("clipboard has no file, image or text")
            out += fs
        else:
            p = Path(it).expanduser()
            if not p.exists():
                raise MorphError(f"no such file: {it}")
            out.append(p.resolve())
    return out


def resolve_target(files, fmt):
    fmt = fmt.lower().lstrip(".")
    base, _, var = fmt.partition(":")
    base = ALIAS.get(base, base)
    tid = f"{base}:{var}" if var else base
    for f in files:
        ids = [t[0] for t in targets(f)]
        if tid not in ids:
            raise MorphError(f"{f.name} can't become '{tid}'. Options: {', '.join(i for i in ids if not i.startswith('tool:'))}")
    return tid


RAN = False


def wait_key():
    """Keep the TUI window open until any key (Esc, q, Enter…) is pressed."""
    print("\n\x1b[2mpress any key to close\x1b[0m", end="", flush=True)
    try:
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            os.read(fd, 1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
    except (OSError, ValueError, ImportError, KeyboardInterrupt):
        pass


def tty_report(results, label, clip):
    return report(None, results, label, to_clip=clip)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--_serve-clip"]:
        return serve_clip(argv[1:])
    if argv[:1] == ["--_preview"]:
        return preview(argv[1] if len(argv) > 1 else "")
    mode = None
    for flag, m in (("--gui", "rofi"), ("--rofi", "rofi"), ("--fzf", "fzf"), ("--tui", "tui")):
        if flag in argv:
            argv.remove(flag)
            mode = m
    hold = "--hold" in argv
    if hold:
        argv.remove("--hold")
    if argv[:1] in (["-h"], ["--help"], ["help"]):
        print(__doc__.strip())
        return 0
    if mode == "tui" and not sys.stdin.isatty():
        cmd = shlex.split(TERMINAL) + [str(SCRIPT), "--fzf", "--hold", *argv]
        sp.Popen(cmd, start_new_session=True)
        return 0
    if mode == "tui":
        mode = "fzf"
    cmd = argv[0] if argv else None
    try:
        if cmd == "selftest":
            if "--ui" in argv:
                return selftest_ui()
            return selftest(keep="--keep" in argv)
        if cmd == "formats":
            for f in cli_inputs(argv[1:]):
                print(f"\x1b[1m{f.name}\x1b[0m")
                for tid, label, note in targets(f):
                    print(f"  {tid:<16} {label:<34} \x1b[2m{note}\x1b[0m")
            return 0
        if cmd == "to":
            ap = argparse.ArgumentParser(prog="morph to")
            ap.add_argument("fmt")
            ap.add_argument("files", nargs="+")
            ap.add_argument("-o", "--out")
            a = ap.parse_args(argv[1:])
            files = cli_inputs(a.files)
            tid = resolve_target(files, a.fmt)
            clip = "clip" in a.files
            results = execute(files, tid, {}, outdir=a.out)
            return 0 if tty_report(results, f"→ {tid}", clip) else 1
        if cmd == "merge":
            ap = argparse.ArgumentParser(prog="morph merge")
            ap.add_argument("files", nargs="+")
            ap.add_argument("-o", "--out")
            ap.add_argument("--a4", action="store_true", help="fit images on A4 pages")
            ap.add_argument("--as", dest="kind", help="pdf|docx|vstack|hstack|text|csv|audio|video")
            a = ap.parse_args(argv[1:])
            files = cli_inputs(a.files)
            kinds = [t[0].split(":", 1)[1] for t in multi_actions(files) if t[0].startswith("merge:")]
            kind = a.kind
            if not kind and a.out:
                oe = ext(a.out)
                kind = {"pdf": "pdf-a4" if a.a4 else "pdf", "docx": "docx", "png": "vstack",
                        "csv": "csv", "txt": "text", "md": "text"}.get(oe)
                if kind is None and cat(a.out) in ("audio", "video"):
                    kind = cat(a.out)
            kind = kind or ("pdf-a4" if a.a4 else (kinds[0] if kinds else None))
            if kind not in kinds:
                raise MorphError(f"can't merge these as '{kind}'. Possible: {', '.join(kinds) or 'none'}")
            out = Path(a.out).expanduser() if a.out else None
            results = execute(files, f"merge:{kind}", {"out": out})
            return 0 if tty_report(results, f"merge {kind}", False) else 1
        if cmd == "pdf":
            ap = argparse.ArgumentParser(prog="morph pdf")
            ap.add_argument("tool", choices=[t[0][5:] for t in PDF_TOOLS] + ["images"])
            ap.add_argument("file")
            ap.add_argument("arg", nargs="?", help="pages spec | angle | password | ebook/printer/screen")
            ap.add_argument("--pages", help="pages for rotate")
            ap.add_argument("-o", "--out")
            a = ap.parse_args(argv[1:])
            files = cli_inputs([a.file])
            params = {}
            if a.tool in ("pages", "remove"):
                params["pages"] = a.arg
            elif a.tool == "rotate":
                params["angle"] = int(a.arg or 90)
                params["pages"] = a.pages
            elif a.tool in ("lock", "unlock"):
                import getpass
                params["password"] = a.arg or getpass.getpass("password: ")
            elif a.tool == "compress":
                params["level"] = a.arg or "ebook"
            tid = "extract:images" if a.tool == "images" else f"tool:{a.tool}"
            results = execute(files, tid, params, outdir=a.out)
            return 0 if tty_report(results, a.tool, False) else 1
        ui = make_ui(mode)
        if cmd == "clip":
            rc = interactive(ui, clip=True)
        else:
            files = cli_inputs(argv) if argv else None
            rc = interactive(ui, files=files)
        if hold and ui.tty and RAN:           # only linger when there's a result to read
            wait_key()
        return rc
    except MorphError as ex:
        if sys.stderr.isatty() or mode != "rofi":
            print(f"\x1b[31mmorph: {ex}\x1b[0m", file=sys.stderr)
        notify("morph", str(ex), "critical")
        if hold:
            wait_key()
        return 1
    except KeyboardInterrupt:
        return 130


# ── self-test ──────────────────────────────────────────────────────────────────
def selftest_ui():
    """Drive real rofi windows with xdotool to check keybindings (needs an unlocked screen)."""
    if not shutil.which("xdotool"):
        print("xdotool missing")
        return 1
    ui = RofiUI()

    def keys(*ks, delay=1.0):
        def go():
            time.sleep(delay)
            for k in ks:
                if k.startswith("type:"):
                    sp.run(["xdotool", "type", "--delay", "25", k[5:]])
                else:
                    sp.run(["xdotool", "key", "--clearmodifiers", k])
                time.sleep(0.15)
        threading.Thread(target=go, daemon=True).start()

    rows = lambda: iter([("A", "alpha", "dir1", "image-x-generic"), ("B", "beta", "dir2", "application-pdf"),
                         ("C", "gamma", "dir3", None)])
    tests = []                                     # note: in rofi, Tab marks the row and moves down
    keys("ctrl+j", "Return"); r = ui.pick(rows(), "test 1/10"); tests.append(("Ctrl+j down, Enter", r.items == ["B"]))
    keys("ctrl+j", "ctrl+j", "ctrl+k", "ctrl+l"); r = ui.pick(rows(), "test 2/10"); tests.append(("Ctrl+k up, Ctrl+l accept", r.items == ["B"]))
    keys("Tab", "ctrl+j", "Tab", "Return"); r = ui.pick(rows(), "test 3/10", multi=True)
    tests.append(("Tab multi-select", sorted(map(str, r.items)) == ["A", "C"]))
    keys("alt+z"); r = ui.pick(rows(), "test 4/10", keys=("zoxide", "back")); tests.append(("Alt+z zoxide key", r.key == "zoxide"))
    keys("ctrl+h"); r = ui.pick(rows(), "test 5/10", keys=("zoxide", "back")); tests.append(("Ctrl+h back", r.key == "back"))
    keys("alt+j"); r = ui.pick(rows(), "test 6/10", keys=("down", "up"), selected=1)
    tests.append(("Alt+j move + selected row", r.key == "down" and r.items == ["B"]))
    keys("type:gam", "Return"); r = ui.pick(rows(), "test 7/10"); tests.append(("fuzzy filter", r.items == ["C"]))
    keys("type:/typed/path", "Return"); r = ui.pick(rows(), "test 8/10")
    tests.append(("typed custom path", r.text == "/typed/path" and not r.items))
    keys("Escape"); r = ui.pick(rows(), "test 9/10"); tests.append(("Esc cancels", r.key == "cancel"))
    keys("ctrl+w", "type:hello", "Return"); a = ui.ask("test 10/10", default="x"); tests.append(("text prompt", a == "hello"))
    for n, ok in tests:
        print(f"{C['ok'] if ok else C['fail']} {n}")
    return 0 if all(ok for _, ok in tests) else 1


def selftest(keep=False):
    global QUIET, HIST, CLIP_RESULT
    QUIET = True
    CLIP_RESULT = False                            # never touch the real clipboard
    root = Path(tempfile.mkdtemp(prefix="morph-selftest-", dir=CACHE.parent if CACHE.parent.exists() else None))
    HIST = root / "history.json"                   # never touch the real frecency history
    os.environ["MORPH_HIST"] = str(HIST)
    os.environ["MORPH_QUIET"] = "1"
    os.environ["MORPH_CLIP_RESULT"] = "0"
    fx = root / "fixtures"
    fx.mkdir()
    t0 = time.time()
    print(f"\x1b[1mmorph self-test\x1b[0m  \x1b[2m{root}\x1b[0m\n\x1b[2mbuilding fixtures…\x1b[0m")
    m = lambda *a: run(["magick", *a])
    m("-seed", "7", "-size", "640x427", "plasma:fractal", "-blur", "0x1", "-quality", "92", fx / "photo.jpg")
    m("-size", "400x300", "xc:none", "-fill", "#e74c3c", "-draw", "circle 200,150 200,40", "-fill", "white",
      "-pointsize", "60", "-gravity", "center", "-annotate", "0", "MORPH", f"PNG32:{fx / 'logo.png'}")
    m("-size", "300x200", "gradient:navy-orange", "-depth", "16", f"PNG48:{fx / 'deep16.png'}")
    m("-delay", "20", "-size", "120x80", "xc:red", "xc:green", "xc:blue", "-loop", "0", fx / "anim.gif")
    m("-size", "1400x260", "xc:white", "-fill", "black", "-pointsize", "80", "-annotate", "+40+170",
      "Quick brown fox 2026", fx / "scan.png")
    m(fx / "photo.jpg", "-quality", "92", fx / "photo.heic")
    m(fx / "logo.png", "-define", "webp:lossless=true", fx / "logo.webp")
    (fx / "art.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200" viewBox="0 0 320 200">'
        '<rect width="320" height="200" fill="#2c3e50"/><circle cx="90" cy="100" r="60" fill="#f1c40f"/>'
        '<path d="M170 160 L230 40 L290 160 Z" fill="#1abc9c"/>'
        '<text x="20" y="190" font-family="DejaVu Sans" font-size="18" fill="white">vector art</text></svg>')
    from docx import Document
    from docx.shared import Inches
    d = Document()
    d.add_heading("Morph quarterly report", 0)
    lorem = ("Integrity matters more than speed when converting documents between formats. "
             "Every paragraph, table cell and heading should survive the round trip unchanged. ")
    for i in range(1, 9):
        d.add_heading(f"Section {i} overview", 1)
        d.add_paragraph(lorem * 3 + f"Unique marker zebra{i} café naïve résumé.")
    tbl = d.add_table(rows=3, cols=3)
    tbl.style = "Table Grid"
    for r in range(3):
        for c in range(3):
            tbl.cell(r, c).text = f"cell{r}{c}"
    d.add_picture(str(fx / "logo.png"), width=Inches(2))
    d.save(fx / "report.docx")
    d2 = Document()
    d2.add_heading("Appendix", 1)
    d2.add_paragraph("Second document for merge testing with marker giraffe.")
    d2.save(fx / "appendix.docx")
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["region", "units", "price"])
    for i, r in enumerate(["north", "south", "east", "west"]):
        ws.append([r, 10 * (i + 1), 2.5 * (i + 1)])
    ws2 = wb.create_sheet("Notes")
    ws2.append(["remark"])
    ws2.append(["quarterly numbers look healthy"])
    wb.save(fx / "sales.xlsx")
    (fx / "data.csv").write_text("name,qty\napple,3\nbanana,5\n")
    (fx / "more.csv").write_text("name,qty\ncherry,7\n")
    (fx / "notes.md").write_text("# Meeting notes\n\nSome **bold** and *italic* text with a [link](https://example.org).\n\n"
                                 "- first item\n- second item\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```python\nprint('hi')\n```\n")
    (fx / "page.html").write_text("<!doctype html><html><head><meta charset='utf-8'><title>t</title></head><body>"
                                  "<h1>Web page title</h1><p>Paragraph with <b>bold</b> words and émoji-free text.</p>"
                                  "<ul><li>alpha</li><li>beta</li></ul></body></html>")
    (fx / "parts").mkdir()
    (fx / "parts" / "chapter.tex").write_text("\\section{Included chapter}\nThis paragraph lives in a separate file pulled in with input, marker okapi.\n")
    (fx / "paper.tex").write_text(
        "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n"
        "\\section{Introduction}\nLaTeX documents compile through tectonic with relative paths intact. "
        "Inline maths $e^{i\\pi}+1=0$ and a figure follow.\n\n"
        "\\includegraphics[width=3cm]{logo.png}\n\n\\input{parts/chapter}\n\\end{document}\n")
    (fx / "plain.txt").write_text("Plain text file.\nSecond line with words to check coverage.\n" * 5)
    ff = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    run(ff + ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=f=440",
              "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", fx / "clip.mp4"])
    run(ff + ["-f", "lavfi", "-i", "sine=f=330", "-t", "2", fx / "tone.wav"])
    job = Job(outdir=root / "fx2")
    pdf_fx = run_convert([fx / "report.docx"], "pdf", job)[0].outs[0]
    shutil.copy(pdf_fx, fx / "report.pdf")
    pptx_fx = convert(fx / "report.pdf", "pptx", job).outs[0]
    shutil.copy(pptx_fx, fx / "slides.pptx")
    job.close()
    shutil.rmtree(root / "fx2", ignore_errors=True)
    print(f"\x1b[2mfixtures ready in {time.time() - t0:.0f}s\x1b[0m\n")

    out_root = root / "out"
    rows = []

    def record(name, results, expect_ok=True):
        for r in results:
            status = r.ok == expect_ok
            rows.append((status, name, r))
            mark = C["ok"] if status else C["fail"]
            detail = r.error or "; ".join(m for l, m in r.checks if l in ("ok", "warn", "fail"))[:150]
            print(f"{mark} {name:<38} \x1b[2m{detail}\x1b[0m")

    # 1) conversion matrix
    for src in sorted(p for p in fx.iterdir() if p.is_file()):
        for tid, label, _ in targets(src):
            if tid.startswith("tool:"):
                continue
            job = Job(outdir=out_root / src.name.replace(".", "_") / tid.replace(":", "_"))
            try:
                rs = run_convert([src], tid, job)
            finally:
                job.close()
            record(f"{src.name} → {tid}", rs)

    # 2) strict lossless guarantees
    print("\n\x1b[1mlossless guarantees\x1b[0m")
    job = Job(outdir=out_root / "lossless")
    r = run_convert([fx / "photo.jpg"], "pdf", job)[0]
    record("jpg→pdf embeds JPEG byte-identical", [r])
    ok = any("byte/pixel-identical" in m for _, m in r.checks)
    rows.append((ok, "  └ byte-identical check present", r))
    for tid in ("tiff", "webp", "bmp"):
        r = run_convert([fx / "logo.png"], tid, job)[0]
        ok = any("pixel-identical" in m for _, m in r.checks)
        rows.append((ok, f"png→{tid} pixel-identical", r))
        print(f"{C['ok'] if ok else C['fail']} png→{tid} pixel-identical")
    r = run_convert([fx / "photo.jpg"], "jxl", job)[0]
    ok = any("bit-exact" in m for l, m in r.checks if l == "ok")
    rows.append((ok, "jpg→jxl bit-exact reconstruction", r))
    print(f"{C['ok'] if ok else C['fail']} jpg→jxl bit-exact reconstruction")
    r = run_convert([fx / "logo.png"], "pdf", job)[0]
    ok = any("identical" in m for _, m in r.checks)
    rows.append((ok, "png(alpha)→pdf pixel-identical", r))
    print(f"{C['ok'] if ok else C['fail']} png(alpha)→pdf pixel-identical")
    job.close()

    # 3) merges
    print("\n\x1b[1mmerges\x1b[0m")
    job = Job()
    mo = out_root / "merge"
    record("merge pdf+jpg+docx+svg+md → pdf",
           [merge([fx / "report.pdf", fx / "photo.jpg", fx / "appendix.docx", fx / "art.svg", fx / "notes.md"],
                  "pdf", mo / "mixed.pdf", job)])
    record("merge images → pdf (A4)", [merge([fx / "photo.jpg", fx / "logo.png", fx / "scan.png"], "pdf-a4", mo / "a4.pdf", job)])
    record("merge docx+docx+md → docx", [merge([fx / "report.docx", fx / "appendix.docx", fx / "notes.md"], "docx", mo / "all.docx", job)])
    record("stack images vertical", [merge([fx / "photo.jpg", fx / "logo.png"], "vstack", mo / "v.png", job)])
    record("stack images horizontal", [merge([fx / "photo.jpg", fx / "logo.png"], "hstack", mo / "h.png", job)])
    record("concat csv", [merge([fx / "data.csv", fx / "more.csv"], "csv", mo / "all.csv", job)])
    record("concat text", [merge([fx / "plain.txt", fx / "notes.md"], "text", mo / "all.txt", job)])
    record("join audio", [merge([fx / "tone.wav", fx / "tone.wav"], "audio", mo / "tones.wav", job)])
    record("join video", [merge([fx / "clip.mp4", fx / "clip.mp4"], "video", mo / "twice.mp4", job)])
    job.close()

    # 4) PDF tools
    print("\n\x1b[1mPDF tools\x1b[0m")
    mixed = mo / "mixed.pdf"
    for tool, params in (("split", {}), ("pages", {"pages": "3,1,2-2"}), ("remove", {"pages": "1"}),
                         ("rotate", {"angle": 90, "pages": "odd"}), ("optimize", {}), ("compress", {"level": "ebook"}),
                         ("lock", {"password": "s3cret"}), ("repair", {}), ("ocrtxt", {})):
        job = Job(outdir=out_root / "tools", params=params)
        record(f"pdf {tool}", [convert(mixed, f"tool:{tool}", job)])
        job.close()
    locked = next((out_root / "tools").glob("*_locked.pdf"))
    job = Job(outdir=out_root / "tools", params={"password": "wrong"})
    record("pdf unlock (wrong password fails)", [convert(locked, "tool:unlock", job)], expect_ok=False)
    job.params = {"password": "s3cret"}
    record("pdf unlock", [convert(locked, "tool:unlock", job)])
    job.close()
    job = Job(outdir=out_root / "tools")
    record("pdf extract embedded images", [convert(mixed, "extract:images", job)])
    scan_pdf = run_convert([fx / "scan.png"], "pdf", job)[0].outs[0]
    r = convert(scan_pdf, "tool:ocr", job)
    record("pdf OCR (searchable)", [r])
    found = "fox" in (text_of(r.outs[0]) or "").lower() if r.outs else False
    rows.append((found, "  └ OCR text layer contains 'fox'", r))
    print(f"{C['ok'] if found else C['fail']}   └ OCR text layer contains 'fox'")
    job.close()
    try:
        parse_pages("9", 3)
        rows.append((False, "page spec range check", Result([], "x")))
    except MorphError:
        rows.append((True, "page spec range check", Result([], "x")))
    assert parse_pages("5-3,1,last", 6) == [4, 3, 2, 0, 5]

    # 5) interactive flows through the scripted UI
    print("\n\x1b[1minteractive flows (scripted UI)\x1b[0m")
    flows = [
        ("pick by typed path → PDF", [{"text": str(fx / "report.docx")}, {"pick": "→ PDF"}]),
        ("multi-select → merge PDF w/ reorder", [
            {"key": "zoxide"}, {"text": str(fx)}, {"pick": ["photo.jpg", "art.svg"]}, {"pick": "Merge → one PDF"},
            {"key": "down", "index": 0}, {"pick": "1."}, {"text": str(out_root / "flow" / "ordered.pdf")}]),
        ("zoxide jump → pick in dir", [{"key": "zoxide"}, {"text": str(fx)}, {"pick": "logo.png"}, {"pick": "→ JPG"}]),
        ("back from actions, then cancel", [{"text": str(fx / "logo.png")}, {"key": "back"}, {"cancel": 1}]),
    ]
    for name, answers in flows:
        os.environ["MORPH_SCRIPT"] = json.dumps(answers)
        ui = make_ui("script")
        try:
            rc = interactive(ui)
            ok = rc == 0 and not ui.answers
        except Exception as ex:
            ok, rc = False, ex
        rows.append((ok, f"flow: {name}", Result([], "flow")))
        print(f"{C['ok'] if ok else C['fail']} flow: {name} \x1b[2m(rc={rc})\x1b[0m")
    ordered = out_root / "flow" / "ordered.pdf"
    if ordered.exists():
        import pikepdf
        with pikepdf.open(ordered) as pdf:
            titles = [o.title for o in pdf.open_outline().root]
        ok = titles == ["art.svg", "photo.jpg"]
        rows.append((ok, "  └ merge order follows Alt+j move", Result([], "flow")))
        print(f"{C['ok'] if ok else C['fail']}   └ merge order follows Alt+j move \x1b[2m{titles}\x1b[0m")

    # 6) CLI entry points (subprocess, exactly as typed in a shell)
    print("\n\x1b[1mCLI\x1b[0m")
    co = out_root / "cli"
    co.mkdir(parents=True, exist_ok=True)
    clis = [
        ("morph to pdf a.docx b.md", ["to", "pdf", str(fx / "appendix.docx"), str(fx / "notes.md"), "-o", str(co)],
         lambda: len(list(co.glob("*.pdf"))) == 2),
        ("morph to jpeg (alias) -o", ["to", "jpeg", str(fx / "logo.png"), "-o", str(co)], lambda: (co / "logo.jpg").exists()),
        ("morph merge -o x.pdf", ["merge", str(fx / "photo.jpg"), str(fx / "report.pdf"), "-o", str(co / "m.pdf")],
         lambda: pdf_npages(co / "m.pdf") == 3),
        ("morph merge --as hstack", ["merge", "--as", "hstack", str(fx / "photo.jpg"), str(fx / "logo.png"), "-o", str(co / "h.png")],
         lambda: (co / "h.png").exists()),
        ("morph pdf pages", ["pdf", "pages", str(fx / "report.pdf"), "2,1", "-o", str(co)],
         lambda: pdf_npages(co / "report_pages.pdf") == 2),
        ("morph pdf rotate --pages", ["pdf", "rotate", str(fx / "report.pdf"), "180", "--pages", "1", "-o", str(co)],
         lambda: (co / "report_rotated.pdf").exists()),
        ("morph formats", ["formats", str(fx / "paper.tex")], lambda: True),
        ("bad target → clean error", ["to", "xlsx", str(fx / "logo.png")], None),
    ]
    for name, args, check in clis:
        r = sp.run([str(SCRIPT), *args], capture_output=True, text=True, timeout=600)
        ok = (r.returncode == 0 and check()) if check else (r.returncode == 1 and "Traceback" not in r.stderr)
        rows.append((ok, f"cli: {name}", Result([], "cli", error=None if ok else (r.stderr or r.stdout)[-300:])))
        print(f"{C['ok'] if ok else C['fail']} cli: {name}")

    passed = sum(1 for s, _, _ in rows if s)
    failed = [(n, r) for s, n, r in rows if not s]
    print(f"\n\x1b[1m{passed}/{len(rows)} passed\x1b[0m in {time.time() - t0:.0f}s")
    for n, r in failed:
        print(f"  {C['fail']} {n}: {r.error or [m for l, m in r.checks if l == 'fail']}")
    if keep:
        print(f"outputs kept in {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main() or 0)
