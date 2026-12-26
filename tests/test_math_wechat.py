"""WeChat exports retain offline math fonts and validate the delivered DOM."""
import inspect
import json
import re
import sys
import types

import css_inline
import pytest

import md2pdf_chrome
from test_typesetting import render


@pytest.mark.integration
def test_wechat_math_cli_preserves_embedded_fonts(tmp_path):
    source = tmp_path / 'math.md'
    source.write_text('# Formula\n\n$x^2 + \\frac{1}{2}$\n', encoding='utf-8')
    target = tmp_path / 'math.wechat.html'
    result = render(source, target, '--format', 'wechat')
    assert result.returncode == 0, result.stderr
    html = target.read_text(encoding='utf-8')
    assert html.count('@font-face') == 20
    assert 'data:font/woff2;base64,' in html
    assert re.search(r'<annotation\b[^>]*encoding="application/x-tex"', html)
    reports = [json.loads(line.partition('FONT_REPORT:')[2])
               for line in result.stderr.splitlines() if line.startswith('FONT_REPORT:')]
    assert len(reports) == 2, 'both pre-transform and delivered artifact need font validation'
    assert any(font['isCustomFont'] and 'KaTeX' in font['familyName']
               for font in reports[-1]['fonts'])
    assert reports[-1]['missing'] == reports[-1]['lastResort'] == []


def test_no_math_inlining_keeps_existing_structure():
    html = ('<html><head><style>@font-face{font-family:Plain;src:url(data:font/woff2;base64,AA==)}'
            'p{color:red}@media print{p{color:black}}</style>'
            '</head><body><p>ordinary</p></body></html>')
    result = md2pdf_chrome.inline_css(html)
    assert '@font-face' not in result
    assert '@media' not in result
    assert 'style="color: red;"' in result
    params = inspect.signature(css_inline.CSSInliner).parameters
    if {'link_tags', 'keep_uninlined_css'} <= params.keys():
        expected = css_inline.CSSInliner(
            link_tags='remove', keep_uninlined_css='none',
        ).inline(html)
    else:
        expected = css_inline.CSSInliner(
            load_remote_stylesheets=False, keep_at_rules=False,
        ).inline(html)
    assert result == expected


def test_inline_css_real_math_keeps_at_rules_and_blocks_external_links():
    math_html = (
        '<html><head><style>@font-face{font-family:KaTeX_Main;src:url(data:font/woff2;base64,AA==)}'
        'p{color:red}</style></head><body><p class="jz-math">x</p></body></html>'
    )
    result = md2pdf_chrome.inline_css(math_html)
    assert '@font-face' in result
    assert 'style="color: red;"' in result

    quoted_link_html = (
        '<html><head><link rel="stylesheet" href="https://example.invalid/a.css">'
        '</head><body><p>blocked</p></body></html>'
    )
    with pytest.raises(md2pdf_chrome.ResourceError):
        md2pdf_chrome.inline_css(quoted_link_html)

    unquoted_link_html = (
        '<html><head><link rel=stylesheet href=https://example.invalid/a.css>'
        '<style>p{color:red}</style></head><body><p>stripped</p></body></html>'
    )
    stripped = md2pdf_chrome.inline_css(unquoted_link_html)
    assert 'example.invalid' not in stripped
    assert '<link' not in stripped
    assert 'style="color: red;"' in stripped


def test_inline_css_new_signature_disables_links_and_maps_at_rules(monkeypatch):
    calls = []

    class FakeNewInliner:
        def __init__(self, *, link_tags=None, keep_uninlined_css=None, **kwargs):
            calls.append((link_tags, keep_uninlined_css, kwargs))

        def inline(self, html):
            return f'new:{html}'

    monkeypatch.setitem(sys.modules, 'css_inline', types.SimpleNamespace(CSSInliner=FakeNewInliner))
    plain_html = '<html><body><p>plain</p></body></html>'
    math_html = '<html><body><p class="jz-math">x</p></body></html>'
    assert md2pdf_chrome.inline_css(plain_html) == f'new:{plain_html}'
    assert md2pdf_chrome.inline_css(math_html) == f'new:{math_html}'
    assert calls == [('remove', 'none', {}), ('remove', 'at_rules', {})]


def test_inline_css_legacy_signature_disables_remote_stylesheets(monkeypatch):
    calls = []

    class FakeLegacyInliner:
        def __init__(self, inline_style_tags=True, keep_at_rules=False, load_remote_stylesheets=True):
            calls.append((load_remote_stylesheets, keep_at_rules))

        def inline(self, html):
            return f'legacy:{html}'

    monkeypatch.setitem(sys.modules, 'css_inline', types.SimpleNamespace(CSSInliner=FakeLegacyInliner))
    plain_html = '<html><body><p>plain</p></body></html>'
    math_html = '<html><body><p class="jz-math">x</p></body></html>'
    assert md2pdf_chrome.inline_css(plain_html) == f'legacy:{plain_html}'
    assert md2pdf_chrome.inline_css(math_html) == f'legacy:{math_html}'
    assert calls == [(False, False), (False, True)]


def test_inline_css_transitional_signature_prefers_new_api(monkeypatch):
    calls = []

    class FakeTransitionalInliner:
        def __init__(
            self,
            *,
            link_tags=None,
            keep_uninlined_css=None,
            load_remote_stylesheets=True,
            keep_at_rules=False,
        ):
            calls.append((link_tags, keep_uninlined_css, load_remote_stylesheets, keep_at_rules))

        def inline(self, html):
            return f'transitional:{html}'

    monkeypatch.setitem(
        sys.modules, 'css_inline', types.SimpleNamespace(CSSInliner=FakeTransitionalInliner)
    )
    plain_html = '<html><body><p>plain</p></body></html>'
    math_html = '<html><body><p class="jz-math">x</p></body></html>'
    assert md2pdf_chrome.inline_css(plain_html) == f'transitional:{plain_html}'
    assert md2pdf_chrome.inline_css(math_html) == f'transitional:{math_html}'
    assert calls == [
        ('remove', 'none', True, False),
        ('remove', 'at_rules', True, False),
    ]


class _UnrelatedInliner:
    def __init__(self, *, minify_css=False):
        pass


class _KwargsOnlyInliner:
    def __init__(self, **kwargs):
        pass


class _PartialNewInliner:
    def __init__(self, *, link_tags=None):
        pass


class _PartialLegacyInliner:
    def __init__(self, *, load_remote_stylesheets=True):
        pass


@pytest.mark.parametrize(
    'inliner_cls',
    [
        _UnrelatedInliner,
        _KwargsOnlyInliner,
        _PartialNewInliner,
        _PartialLegacyInliner,
        123,
        None,
    ],
    ids=[
        'unrelated-kwargs',
        'kwargs-only',
        'partial-new',
        'partial-legacy',
        'non-callable',
        'missing',
    ],
)
def test_inline_css_unsupported_signature_fails_closed(monkeypatch, inliner_cls):
    called = []
    if isinstance(inliner_cls, type):
        def _inline(self, html):
            called.append(html)
            return html

        monkeypatch.setattr(inliner_cls, 'inline', _inline, raising=False)
        fake_mod = types.SimpleNamespace(CSSInliner=inliner_cls)
    elif inliner_cls is None:
        fake_mod = types.SimpleNamespace()
    else:
        fake_mod = types.SimpleNamespace(CSSInliner=inliner_cls)

    monkeypatch.setitem(sys.modules, 'css_inline', fake_mod)
    with pytest.raises(md2pdf_chrome.ResourceError):
        md2pdf_chrome.inline_css('<html><body><p>blocked</p></body></html>')
    assert not called


@pytest.mark.integration
@pytest.mark.parametrize('existing', [False, True])
@pytest.mark.parametrize('damage', ['resource', 'math'])
def test_wechat_validates_transformed_artifact_before_delivery(tmp_path, monkeypatch, existing, damage):
    source = tmp_path / 'math.md'
    source.write_text('$x^2$\n', encoding='utf-8')
    target = tmp_path / 'math.wechat.html'
    if existing:
        target.write_bytes(b'accepted original')
    original_inline = md2pdf_chrome.inline_css

    def damaged_inline(html):
        html = original_inline(html)
        if damage == 'resource':
            return html.replace('</body>', '<div style="background-image:url(https://example.invalid/blocked.png)">blocked</div></body>')
        return re.sub(r'(<span[^>]*class="[^"]*katex-html[^"]*"[^>]*style=")[^"]*',
                      r'\1display:none;', html)

    monkeypatch.setattr(md2pdf_chrome, 'inline_css', damaged_inline)
    error = md2pdf_chrome.ResourceError if damage == 'resource' else md2pdf_chrome.MathRenderError
    with pytest.raises(error):
        md2pdf_chrome.md_to_output(source, target, fmt='wechat')
    if existing:
        assert target.read_bytes() == b'accepted original'
    else:
        assert not target.exists()
