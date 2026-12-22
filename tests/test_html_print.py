import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
import threading

import pytest
from pypdf import PdfReader

from html2pdf_chrome import geometry

ROOT = Path(__file__).resolve().parents[1]


def run(source, target, *options, error=None):
    proc = subprocess.run([sys.executable, ROOT / 'scripts/html2pdf_chrome.py', source, target, *options],
                          text=True, capture_output=True, timeout=60)
    if error:
        assert proc.returncode and error in proc.stderr, proc.stderr
        assert target.read_bytes() == b'previous'
    else:
        assert proc.returncode == 0, proc.stderr
    return next((json.loads(line.partition(':')[2]) for line in proc.stdout.splitlines()
                 if line.startswith('PAGINATION_REPORT:')), None)


@pytest.mark.parametrize('size,margin', [('A3','1'), ('12x20','10mm'), ('Letter','-1'), ('A4','1 2 3 4 5')])
def test_invalid_geometry(size, margin):
    with pytest.raises(ValueError):
        geometry(size, margin)


@pytest.mark.integration
def test_print_study(tmp_path):
    target = tmp_path / 'study.pdf'
    report = run(ROOT / 'tests/fixtures/print.html', target, '--preview', tmp_path, '--verify-strict')
    reader = PdfReader(target)
    assert reader.outline and '/StructTreeRoot' in reader.root_object
    pages = [p.extract_text() for p in reader.pages]
    assert len(pages) >= 4 and len(list(tmp_path.glob('*.png'))) == len(pages)
    assert not report['overflow'] and report['fonts']['ready'] and not report['fonts']['missing']
    assert report['printableWidth'] == pytest.approx(174*96/25.4, abs=.1)
    assert all(p['warning'] != 'blank' for p in report['pages'])
    for i in range(1, 19):
        assert sum(f'Start {i}.' in p and f'End {i}.' in p for p in pages) == 1
    for title, body in [('Sampling windows','Start 1.'), ('Extended observations','Interval 1.'),
                        ('Reading register','Bin 0.'), ('Boundary notes','Last interval')]:
        assert any(title in p and body in p for p in pages)
    assert sum('Interval ' in p for p in pages) >= 2
    assert sum('Window ID' in p for p in pages) >= 2
    assert all('Window ID' in p for p in pages if 'Bin ' in p)
    for i in range(96):
        assert sum(p.count(f'Bin {i}.') for p in pages) == 1


@pytest.mark.integration
@pytest.mark.parametrize('size,expected', [('Letter',(612,792)), ('A4-landscape',(842,595)), ('800x900',(600,675))])
def test_paper(tmp_path, size, expected):
    source, target = tmp_path/'in.html', tmp_path/'out.pdf'
    source.write_text('<style>@page{size:A4;margin:0}</style><h1>Example</h1>')
    report = run(source, target, '--page-size',size,'--margin','15mm 10mm','--header','Series',
                 '--footer','Page {page} / {pages}','--no-outline','--no-tagged','--verify')
    reader = PdfReader(target)
    assert not reader.outline and '/StructTreeRoot' not in reader.root_object
    text = reader.pages[0].extract_text()
    assert 'Series' in text and 'Page 1 / 1' in text
    p = report['pages'][0]
    assert (p['widthPt'],p['heightPt']) == pytest.approx(expected,abs=1)


@pytest.mark.integration
@pytest.mark.parametrize('html,error', [
    ('<div class="wide" style="width:1200px">wide</div>', 'Horizontal overflow'),
    ('<p>Before</p><div style="break-before:page;height:100px"></div><p style="break-before:page">After</p>', 'unexpected blank'),
    ('<img src="data:image/png;base64,AAAA">', 'LOCAL_IMAGE_ERRORS'),
    ('<img src="https://assets.example/test.png">', 'offline by default'),
    ('<link rel="stylesheet" href="../outside.css">', 'escapes authorized roots'),
])
def test_preserve_target(tmp_path, html, error):
    source, target = tmp_path/'in.html', tmp_path/'out.pdf'
    source.write_text(html)
    target.write_bytes(b'previous')
    report = run(source,target,'--verify-strict',error=error)
    if 'wide' in html:
        assert any(e['className']=='wide' and e['tag']=='div' and e['px']>500 for e in report['overflow'])
    if 'Before' in html:
        assert report['pages'][1]['warning']=='blank'


@pytest.mark.integration
def test_author_layout_and_roots(tmp_path):
    folder = tmp_path/'doc'
    folder.mkdir()
    source, target = folder/'in.html', tmp_path/'out.pdf'
    (tmp_path/'style.css').write_text('@page{size:640px 800px;margin:20px} .hide{display:none}')
    source.write_text('<link rel="stylesheet" href="../style.css"><span class="hide">Removed</span>'
                      '<div style="height:100vh;overflow:hidden;position:sticky">Kept</div>'
                      '<div style="position:fixed">Label</div>')
    report = run(source,target,'--resource-root',tmp_path,'--no-inject-pagination','--outline','--tagged')
    assert report['printableWidth']==600 and report['pages'][0]['widthPt']==pytest.approx(480,abs=1)
    assert 'Removed' not in PdfReader(target).pages[0].extract_text()
    assert {'sticky','fixed','overflow hidden','viewport height (100vh)'} <= {w['reason'] for w in report['warnings']}


@pytest.mark.integration
def test_explicit_origin(tmp_path):
    class Styles(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type','text/css')
            self.end_headers()
            self.wfile.write(b'p {display:none}')

    source, target = tmp_path/'in.html', tmp_path/'out.pdf'
    with HTTPServer(('127.0.0.1',0), Styles) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        source.write_text(f'<link rel="stylesheet" href="{origin}/style.css"><h1>Visible</h1><p>Hidden</p>')
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            run(source,target,'--allow-origin',origin)
        finally:
            server.shutdown()
            thread.join()
    text = PdfReader(target).pages[0].extract_text()
    assert 'Visible' in text and 'Hidden' not in text
