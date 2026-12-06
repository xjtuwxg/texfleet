#!/bin/sh
# Re-fetch the vendored frontend libraries (CodeMirror 5, pdf.js legacy build).
# Only needed when upgrading them; the results are committed under texfleet/static/vendor.
set -eu
CM_VER=5.65.21
PDFJS_VER=4.10.38
HERE=$(cd "$(dirname "$0")/.." && pwd)
OUT="$HERE/texfleet/static/vendor"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cd "$TMP"
npm pack --silent "codemirror@$CM_VER" "pdfjs-dist@$PDFJS_VER" >/dev/null
mkdir cm pdfjs
tar xzf "codemirror-$CM_VER.tgz" -C cm
tar xzf "pdfjs-dist-$PDFJS_VER.tgz" -C pdfjs
CM=cm/package
rm -rf "$OUT"; mkdir -p "$OUT/codemirror" "$OUT/pdfjs"
# One concatenated CodeMirror bundle: core, modes, addons.
cat $CM/lib/codemirror.js $CM/addon/mode/simple.js \
    $CM/mode/stex/stex.js $CM/mode/python/python.js $CM/mode/javascript/javascript.js \
    $CM/mode/markdown/markdown.js $CM/mode/yaml/yaml.js $CM/mode/shell/shell.js \
    $CM/mode/toml/toml.js $CM/mode/clike/clike.js $CM/mode/go/go.js $CM/mode/rust/rust.js \
    $CM/mode/diff/diff.js $CM/mode/css/css.js $CM/mode/xml/xml.js $CM/mode/htmlmixed/htmlmixed.js \
    $CM/addon/dialog/dialog.js $CM/addon/search/searchcursor.js $CM/addon/search/search.js \
    $CM/addon/search/jump-to-line.js $CM/addon/search/match-highlighter.js \
    $CM/addon/edit/matchbrackets.js $CM/addon/edit/closebrackets.js \
    $CM/addon/selection/active-line.js $CM/addon/comment/comment.js \
    $CM/addon/scroll/annotatescrollbar.js $CM/addon/search/matchesonscrollbar.js \
    > "$OUT/codemirror/codemirror.bundle.js"
cp $CM/keymap/vim.js "$OUT/codemirror/vim.js"
cat $CM/lib/codemirror.css $CM/addon/dialog/dialog.css $CM/addon/search/matchesonscrollbar.css \
    > "$OUT/codemirror/codemirror.bundle.css"
cp $CM/LICENSE "$OUT/codemirror/LICENSE"
P=pdfjs/package
cp $P/legacy/build/pdf.min.mjs $P/legacy/build/pdf.worker.min.mjs "$OUT/pdfjs/"
cp $P/LICENSE "$OUT/pdfjs/LICENSE"
printf 'codemirror %s\npdfjs-dist %s (legacy build)\n' "$CM_VER" "$PDFJS_VER" > "$OUT/VERSIONS"
echo "vendored into $OUT"
