#!/usr/bin/env bash
# Install morph: Python venv + `morph` command + ~/.scripts link. Safe to re-run.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
venv="$HOME/.local/share/morph/venv"

echo "→ Python environment: $venv"
mkdir -p "$(dirname "$venv")"
if command -v uv >/dev/null 2>&1; then
    [ -x "$venv/bin/python" ] || uv venv --python 3.12 "$venv"
    uv pip install --python "$venv/bin/python" -r "$here/requirements.txt"
    # PyMuPDF 2.x drags in optional layout/AI extras (~90 MB) that morph never imports
    uv pip uninstall --python "$venv/bin/python" pymupdf-layout pymupdf4llm onnxruntime \
        networkx protobuf flatbuffers >/dev/null 2>&1 || true
else
    [ -x "$venv/bin/python" ] || python3 -m venv "$venv"
    "$venv/bin/pip" install -q -r "$here/requirements.txt"
    "$venv/bin/pip" uninstall -q -y pymupdf-layout pymupdf4llm onnxruntime \
        networkx protobuf flatbuffers >/dev/null 2>&1 || true
fi

chmod +x "$here/morph.py"
mkdir -p "$HOME/.local/bin" "$HOME/.scripts"
ln -sfn "$here/morph.py" "$HOME/.scripts/morph.py"
ln -sfn "$HOME/.scripts/morph.py" "$HOME/.local/bin/morph"
echo "→ linked ~/.scripts/morph.py and ~/.local/bin/morph"

missing=()
for c in rofi fzf fd zoxide xclip notify-send magick pdftocairo pdfinfo soffice pandoc tectonic gs \
         tesseract ffmpeg ffprobe cjxl rsvg-convert chafa kitty glow bat w3m eza jq bsdtar; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
done
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "4.0")' 2>/dev/null || missing+=("python-gobject+gtk4")
if [ ${#missing[@]} -gt 0 ]; then
    echo "⚠ missing tools (some features will be unavailable): ${missing[*]}"
fi

grep -q "morph.py" "$HOME/.config/i3/config" 2>/dev/null \
    || echo "→ add the hotkeys: cat $here/extras/i3.conf >> ~/.config/i3/config && i3-msg reload"
echo "✓ done. Verify with:  morph selftest"
