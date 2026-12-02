import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker, packer = load('check_epub'), load('make_epub')
CONTAINER = '''<container xmlns='urn:oasis:names:tc:opendocument:xmlns:container'><rootfiles><rootfile full-path='Book/package.opf'/></rootfiles></container>'''
OPF = '''<package xmlns='http://www.idpf.org/2007/opf' version='3.0'><manifest><item id='body' href='body.xhtml' media-type='application/xhtml+xml'/></manifest><spine><itemref idref='body'/></spine></package>'''
HEAD = '''<html xmlns='http://www.w3.org/1999/xhtml' xmlns:epub='http://www.idpf.org/2007/ops'><head><title>Test</title></head><body>'''
REF = '''<a id='r1' class='xref' href='#n1' epub:type='noteref' role='doc-noteref'>[1]</a>'''
NOTE = '''<p id='n1' class='ann-entry' epub:type='footnote' role='doc-footnote'><span class='ann-label'>[1]</span> Note text <a class='xback' href='#r1'>Back</a></p>'''


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def entries(self, body=REF + NOTE):
        return {'mimetype': b'application/epub+zip',
                'META-INF/container.xml': CONTAINER.encode(),
                'Book/package.opf': OPF.encode(),
                'Book/body.xhtml': (HEAD + body + '</body></html>').encode()}

    def check(self, entries):
        book = self.root / 'book.epub'
        with ZipFile(book, 'w', compression=ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data, compress_type=ZIP_STORED if name == 'mimetype' else ZIP_DEFLATED)
        output = io.StringIO()
        with patch.object(sys, 'argv', ['check_epub.py', str(book), '--json']), contextlib.redirect_stdout(output):
            status = checker.main()
        result = json.loads(output.getvalue())
        self.assertEqual(status, 0 if result['ok'] else 1)
        return result

    def test_semantic_notes_are_counted(self):
        result = self.check(self.entries())
        self.assertTrue(result['ok'], result)
        self.assertEqual((result['stats']['noteref'], result['stats']['note_targets']), (1, 1))

    def test_no_notes_is_valid(self):
        result = self.check(self.entries('<p>Body</p>'))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['warnings'], [])

    def test_wrong_backlink_fails(self):
        self.assertFalse(self.check(self.entries(REF + NOTE.replace('#r1', '#n1')))['ok'])

    def test_wrong_label_fails(self):
        self.assertFalse(self.check(self.entries(REF + NOTE.replace('[1]', '[2]')))['ok'])

    def test_orphan_note_fails(self):
        self.assertFalse(self.check(self.entries(NOTE))['ok'])

    def test_equal_counts_wrong_mapping_fails(self):
        other_ref = REF.replace('r1', 'r2')
        other_note = NOTE.replace('n1', 'n2').replace('r1', 'r2')
        self.assertFalse(self.check(self.entries(REF + other_ref + NOTE + other_note))['ok'])

    def test_valid_many_to_one_note(self):
        other_ref = REF.replace('r1', 'r2')
        note = NOTE.replace('</p>', '''<a class='xback' href='#r2'>Back</a></p>''')
        result = self.check(self.entries(REF + other_ref + note))
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['stats']['shared_note_targets'], 1)

    def test_valid_cross_file_note(self):
        entries = self.entries(REF.replace('#n1', 'text00004.html#n1'))
        entries['Book/text00004.html'] = (HEAD + NOTE.replace('#r1', 'body.xhtml#r1') + '</body></html>').encode()
        self.assertTrue(self.check(entries)['ok'])

    def test_nested_link_fails(self):
        self.assertFalse(self.check(self.entries('''<p><a href='#a' id='a'><a href='#a'>nested</a></a></p>'''))['ok'])

    def test_nested_paragraph_fails(self):
        self.assertFalse(self.check(self.entries('<p>Outer<p>Inner</p></p>'))['ok'])

    def test_duplicate_id_fails(self):
        self.assertFalse(self.check(self.entries('''<p id='a'>One</p><p id='a'>Two</p>'''))['ok'])

    def test_missing_fragment_fails(self):
        self.assertFalse(self.check(self.entries('''<p><a href='#missing'>Bad</a></p>'''))['ok'])

    def test_percent_encoded_image_resolves(self):
        entries = self.entries('''<p><img src='my%20pic.png' alt='picture'/></p>''')
        entries['Book/my pic.png'] = b'fixture image'
        self.assertTrue(self.check(entries)['ok'])

    def test_invalid_utf8_fails(self):
        entries = self.entries()
        entries['Book/body.xhtml'] = entries['Book/body.xhtml'].replace(b'Note text', b'Note' + bytes([255]) + b'text')
        self.assertFalse(self.check(entries)['ok'])

    def test_broken_ncx_link_fails(self):
        entries = self.entries()
        entries['Book/toc.ncx'] = b'''<ncx><content src='missing.xhtml'/></ncx>'''
        self.assertFalse(self.check(entries)['ok'])

    def resource_tree(self):
        source = self.root / 'resources'
        for name, data in self.entries().items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return source

    def test_packer_preserves_non_oebps_layout(self):
        output = self.root / 'new.epub'
        packer.package(self.resource_tree(), output)
        with ZipFile(output) as archive:
            self.assertEqual(archive.namelist()[0], 'mimetype')
            self.assertEqual(archive.getinfo('mimetype').compress_type, ZIP_STORED)
            self.assertEqual({n: archive.read(n) for n in archive.namelist()}, self.entries())

    def test_packer_refuses_overwrite(self):
        output = self.root / 'existing.epub'
        output.write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            packer.package(self.resource_tree(), output)
        self.assertEqual(output.read_bytes(), b'keep')

    def test_packer_refuses_output_in_resources(self):
        source = self.resource_tree()
        with self.assertRaises(ValueError):
            packer.package(source, source / 'new.epub')

    def test_packer_rejects_mimetype_newline(self):
        source = self.resource_tree()
        (source / 'mimetype').write_bytes(b'application/epub+zip' + bytes([10]))
        with self.assertRaises(ValueError):
            packer.package(source, self.root / 'new.epub')

    def test_cli_outputs_utf8_json_with_cjk_without_x_utf8(self):
        book = self.root / '中文测试书籍.epub'
        entries = self.entries('<p>正文</p><p><a href="#missing">断链</a></p>')
        with ZipFile(book, 'w', compression=ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(
                    name,
                    data,
                    compress_type=ZIP_STORED if name == 'mimetype' else ZIP_DEFLATED,
                )
        proc = subprocess.run(
            [sys.executable, '-B', str(SCRIPTS / 'check_epub.py'), str(book), '--json'],
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout.decode('utf-8'))
        self.assertFalse(payload['ok'])
        self.assertTrue(any('missing fragment' in item for item in payload['problems']))


if __name__ == '__main__':
    unittest.main()
