#!/usr/bin/env bash
# Package an unpacked EPUB directory. The mimetype file must be first and
# stored uncompressed, otherwise many readers reject the book.
#
# Usage:
#   ./make_epub.sh <build-dir> <output.epub>
#
# <build-dir> must contain:
#   mimetype
#   META-INF/container.xml
#   resources at the OPF location declared in container.xml
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 <build-dir> <output.epub>" >&2
  exit 2
fi

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec "${PYTHON:-python3}" "$script_dir/make_epub.py" "$1" "$2"
