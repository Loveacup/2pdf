#!/usr/bin/env python3
"""Print controlled local HTML with Chromium and inspect the staged PDF."""
import argparse
from html import escape
import json
from pathlib import Path
import re
import subprocess
import sys

from font_readiness import check_font_report, font_check_js
from image_assets import local_image_check_js
from md2pdf_chrome import _find_system_chrome, _node_env
from pdf_delivery import staged_pdf, run_render_process
from print_layout import KEEP_RATIO
from resource_policy import ResourcePolicy, browser_resource_check_js
from verify_pdf import verify, failed, render_report


PAPER = {'A4': (210, 297), 'Letter': (215.9, 279.4), 'A4-landscape': (297, 210)}


def geometry(size, margin):
    if size in PAPER:
        width, height = (n * 96 / 25.4 for n in PAPER[size])
    elif re.fullmatch(r'\d+[xX]\d+', size):
        width, height = map(int, size.lower().split('x'))
    else:
        raise ValueError('Use A4, Letter, A4-landscape or WIDTHxHEIGHT in CSS pixels')
    values = []
    for part in margin.split():
        match = re.fullmatch(r'(\d+(?:\.\d+)?)(mm|cm|in|px|pt)?', part)
        if not match:
            raise ValueError('Invalid margin length')
        values.append(float(match[1]) * {'mm': 96/25.4, 'cm': 96/2.54, 'px': 1,
                                        'in': 96, 'pt': 96/72}[match[2] or 'mm'])
    if not 1 <= len(values) <= 4:
        raise ValueError('Use one to four margin lengths in CSS order')
    top, right, bottom, left = (values * 4 if len(values) == 1 else values * 2 if len(values) == 2
                                else values + [values[1]] if len(values) == 3 else values)
    if width - left - right < 1 or height - top - bottom < 1:
        raise ValueError('Margins leave no printable area')
    return dict(width=width, height=height, margins=dict(top=top, right=right, bottom=bottom, left=left))


def template(text):
    if not text:
        return '<span></span>'
    body = escape(text).replace('{page}', '<span class="pageNumber"></span>').replace(
        '{pages}', '<span class="totalPages"></span>')
    return f'<div style="width:100%;text-align:center;font-size:9px">{body}</div>'


def render(args, staged):
    source = args.source.resolve(strict=True)
    policy = ResourcePolicy(source, args.resource_root, args.allow_origin)
    options = geometry(args.page_size or 'A4', args.margin or '18mm')
    options.update(source=str(source), output=str(staged), inject=args.inject_pagination,
                   sizeOverride=bool(args.page_size), marginOverride=args.margin is not None,
                   ratio=KEEP_RATIO, header=template(args.header), footer=template(args.footer),
                   bars=bool(args.header or args.footer), outline=args.outline, tagged=args.tagged,
                   python=sys.executable, scripts=str(Path(__file__).resolve().parent), chrome=_find_system_chrome(),
                   roots=[str(p) for p in policy.roots[1:]], origins=args.allow_origin)
    # Resolve intercepted requests through the same Python root and redirect policy as Markdown.
    script = Path(__file__).with_name('html_print.js').read_text(encoding='utf-8')
    script = script.replace('/* image check */', local_image_check_js()).replace(
        '/* font check */', font_check_js()).replace('/* resource check */', browser_resource_check_js())
    driver = staged.parent / 'print.cjs'
    driver.write_text(script, encoding='utf-8')
    result = run_render_process(['node', str(driver), json.dumps(options)], env=_node_env(), text=True)
    if result.returncode and result.returncode != 7:
        raise RuntimeError(result.stderr.strip() or 'Chromium print failed')
    try:
        fonts = check_font_report(result.stdout)
    except RuntimeError as error:
        print('PAGINATION_REPORT:' + json.dumps({'pages': [], 'fonts': {
            'ready': False, 'missing': re.findall(r'U\+[0-9A-F]+', str(error)), 'error': str(error)}}))
        raise
    layout = json.loads(next(line[7:] for line in result.stdout.splitlines() if line.startswith('LAYOUT:')))
    layout['fonts'] = dict(ready=True, missing=fonts['missing'], lastResort=fonts['lastResort'],
                           families=[f['familyName'] for f in fonts['fonts']])
    return layout


def inspect_pages(path, report, preview, bars):
    import pymupdf
    if preview:
        preview.mkdir(parents=True, exist_ok=True)
    report['pages'] = []
    with pymupdf.open(path) as pdf:
        for page in pdf:
            area = page.rect
            if bars:
                area.y0 += report['margins']['top'] * .75
                area.y1 -= report['margins']['bottom'] * .75
            chars = len(''.join(page.get_text(clip=area).split()))
            # Rasterize textless pages too. A vector or image cover can be intentional.
            blank = False
            if not chars:
                raster = page.get_pixmap(clip=area, colorspace=pymupdf.csGRAY)
                blank = raster.samples.count(255) == raster.width * raster.height
            warning = 'blank' if blank else 'sparse' if chars < 80 else None
            report['pages'].append(dict(page=page.number + 1, widthPt=round(page.rect.width, 2),
                                        heightPt=round(page.rect.height, 2), chars=chars, warning=warning))
            if preview:
                page.get_pixmap(dpi=120).save(preview / f'page-{page.number + 1:03}.png')
    print('PAGINATION_REPORT:' + json.dumps(report, ensure_ascii=False), flush=True)
    for p in report['pages']:
        print(f"Page {p['page']} | {p['widthPt']} x {p['heightPt']} pt | {p['chars']} characters {p['warning'] or ''}")
    for item in report['overflow'] + report['warnings']:
        print(f"{item['tag']}.{item['className']} | {item['reason']} {item.get('px', '')}")
    print('Fonts ready | missing glyphs:', len(report['fonts']['missing']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path, nargs='?')
    parser.add_argument('--page-size', help='A4 (fallback), Letter, A4-landscape or WxH in px')
    parser.add_argument('--margin', help='CSS order, 1–4 lengths, default 18mm')
    parser.add_argument('--header')
    parser.add_argument('--footer')
    parser.add_argument('--preview', type=Path, metavar='DIR')
    for flag in ('verify', 'verify-strict'):
        parser.add_argument('--' + flag, action='store_true')
    for flag in ('outline', 'tagged', 'inject-pagination'):
        parser.add_argument('--' + flag, action=argparse.BooleanOptionalAction, default=True)
    for flag in ('resource-root', 'allow-origin'):
        parser.add_argument('--' + flag, action='append', default=[])
    args = parser.parse_args()
    target = args.output or args.source.with_suffix('.pdf')
    if args.source.suffix.lower() not in ('.html', '.htm') or target.suffix.lower() != '.pdf':
        parser.error('Expected HTML input and PDF output')
    if target.is_symlink() or target.resolve() == args.source.resolve():
        parser.error('Unsafe output path')
    with staged_pdf(target, args.source) as staged:
        report = render(args, staged)
        inspect_pages(staged, report, args.preview, args.header or args.footer)
        if args.verify or args.verify_strict:
            checks = verify(staged)
            render_report(checks)
            if failed(checks, strict=args.verify_strict):
                raise RuntimeError('PDF verification failed')
        if args.verify_strict and (report['overflow'] or any(p['warning'] == 'blank' for p in report['pages'])):
            raise RuntimeError('Horizontal overflow or unexpected blank page')


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired, ImportError) as error:
        sys.exit(f'HTML print failed: {error}')
