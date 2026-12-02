#!/usr/bin/env python3
"""Package an EPUB resource tree without replacing an existing output."""
import argparse
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


def package(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_dir():
        raise ValueError("Source must be a resource directory")
    if output.exists():
        raise FileExistsError("Refusing to overwrite: %s" % output)
    if output.is_relative_to(source):
        raise ValueError("Output must be outside the resource directory")
    if (source / "mimetype").read_bytes() != b"application/epub+zip":
        raise ValueError("mimetype must contain exactly application/epub+zip")
    container = ET.parse(source / "META-INF/container.xml")
    rootfiles = container.findall(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
    if not rootfiles:
        raise ValueError("No rootfile in container.xml")
    for rootfile in rootfiles:
        path = rootfile.get("full-path", "")
        if not path or "\\" in path or ".." in path.split("/"):
            raise ValueError("Invalid rootfile path")
        opf = (source / path).resolve()
        if not opf.is_relative_to(source) or not opf.is_file():
            raise ValueError("Missing or unsafe rootfile: %s" % path)
        ET.parse(opf)
    files = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(source):
            raise ValueError("Symlink or resource outside source: %s" % path)
        if path.is_file():
            files.append(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        with output.open("xb") as stream:
            created = True
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                archive.write(source / "mimetype", "mimetype", compress_type=ZIP_STORED)
                for path in files:
                    name = path.relative_to(source).as_posix()
                    if name != "mimetype":
                        archive.write(path, name)
    except Exception:
        if created:
            output.unlink(missing_ok=True)
        raise
    return output


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("output")
    args = parser.parse_args()
    try:
        output = package(args.source, args.output)
    except (OSError, ValueError, ET.ParseError) as error:
        print("ERROR: %s" % error, file=sys.stderr)
        return 1
    print("wrote %s (%s bytes)" % (output, output.stat().st_size))
    return 0


if __name__ == "__main__":
    sys.exit(main())
