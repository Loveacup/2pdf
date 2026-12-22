'use strict';
const {chromium} = require('playwright');
const {execFile} = require('node:child_process');
const {promisify} = require('node:util');
const {pathToFileURL} = require('node:url');
const cfg = JSON.parse(process.argv[2]);

// Keep the browser offline even when a caller explicitly grants an HTTP origin.
const loader = `
import json, sys
from resource_policy import ResourcePolicy
source, roots, origins, url = json.loads(sys.argv[1])
print(ResourcePolicy(source, roots, origins).resource(url), end='')`;

async function load(context, blockedResources) {
  const origin = 'https://print.invalid';
  const entry = origin + pathToFileURL(cfg.source).pathname;
  await context.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    try {
      if (url.href === entry && request.isNavigationRequest()) {
        return await route.fulfill({path: cfg.source, contentType: 'text/html; charset=utf-8',
          headers: {'Content-Security-Policy': "connect-src 'none'; object-src 'none'; worker-src 'none'; form-action 'none'",
                    'X-DNS-Prefetch-Control': 'off'}});
      }
      if (request.method() !== 'GET') throw Error('Only read-only resources are supported');
      const resource = url.origin === origin ? 'file://' + url.pathname : url.href;
      const {stdout} = await promisify(execFile)(cfg.python, ['-B', '-c', loader,
        JSON.stringify([cfg.source, cfg.roots, cfg.origins, resource])],
        {cwd: cfg.scripts, maxBuffer: 128 * 1024 * 1024});
      const comma = stdout.indexOf(',');
      await route.fulfill({contentType: stdout.slice(5, stdout.indexOf(';')),
        body: Buffer.from(stdout.slice(comma + 1), 'base64'), headers: {'Access-Control-Allow-Origin': '*'}});
    } catch (error) {
      blockedResources.push(error.stderr || error.message);
      await route.abort('blockedbyclient');
    }
  });
  const page = await context.newPage();
  await page.addInitScript(() => {
    window.__resourceViolations = [];
    document.addEventListener('securitypolicyviolation', e => window.__resourceViolations.push(e.violatedDirective));
  });
  await page.emulateMedia({media: 'print'});
  await page.goto(entry, {waitUntil: 'load'});
  return page;
}

function paper({width, height, margins, sizeOverride, marginOverride, inject}) {
  const warnings = [];
  const probe = document.createElement('div');
  probe.style.cssText = 'all:initial!important;position:absolute!important;visibility:hidden!important';
  document.body.append(probe);
  function pixels(value) {
    probe.style.removeProperty('width');
    probe.style.setProperty('width', value, 'important');
    if (!probe.style.width) throw Error('Unsupported page length ' + value);
    return parseFloat(getComputedStyle(probe).width);
  }
  function readRules(rules) {
    for (const rule of rules) {
      if (rule instanceof CSSMediaRule && matchMedia(rule.conditionText).matches) readRules(rule.cssRules);
      if (!(rule instanceof CSSPageRule)) continue;
      if (rule.selectorText) {
        warnings.push({tag:'@page', className:rule.selectorText, reason:'variant uses base measurements'});
        continue;
      }
      if (!sizeOverride && rule.style.size && rule.style.size !== 'auto') {
        const size = rule.style.size.toLowerCase();
        const parts = size.split(/\s+/).filter(x => !['portrait','landscape'].includes(x));
        const named = {a4:['210mm','297mm'], letter:['8.5in','11in'], a3:['297mm','420mm'],
                       a5:['148mm','210mm'], legal:['8.5in','14in']};
        if (parts.length) {
          const lengths = named[parts[0]] || parts;
          width = pixels(lengths[0]); height = pixels(lengths[1] || lengths[0]);
        }
        if (size.includes('landscape')) [width,height] = [height,width];
      }
      if (!marginOverride) for (const side of Object.keys(margins)) {
        const value = rule.style.getPropertyValue('margin-' + side);
        if (value && value !== 'auto') margins[side] = pixels(value);
      }
    }
  }
  for (const sheet of document.styleSheets) {
    if (!sheet.disabled && matchMedia(sheet.media.mediaText || 'all').matches) {
      try { readRules(sheet.cssRules); }
      catch (e) {
        if (e.name !== 'SecurityError') throw e;
        warnings.push({tag:'link',className:'',reason:'cross-origin page rules unavailable'});
      }
    }
  }
  probe.remove();
  const w = width - margins.left - margins.right, h = height - margins.top - margins.bottom;
  if (!(w >= 1 && h >= 1)) throw Error('Invalid printable area');
  if (inject || sizeOverride || marginOverride) {
    const style = document.createElement('style');
    const size = inject || sizeOverride ? `size:${width}px ${height}px!important;` : '';
    const margin = inject || marginOverride ? `margin:${Object.values(margins).map(n=>n+'px').join(' ')}!important;` : '';
    style.textContent = `@page{${size}${margin}}` + (inject ? `@media print {
      h1,h2,h3,h4,h5,h6 {break-after:avoid!important}
      p,li,ul,ol {orphans:3;widows:3}
      thead {display:table-header-group!important;break-inside:avoid}
    }` : '');
    document.head.append(style);
  }
  return {width,height,margins,w,h,warnings};
}

function paginate({w,h,warnings,inject,ratio}) {
  const overflow = [], changes = [];
  const describe = (el,reason) => ({tag:el.localName,className:el.getAttribute('class') || '',reason});
  for (const el of document.querySelectorAll('img,svg:not(svg svg)')) {
    const box = el.getBoundingClientRect();
    const parent = getComputedStyle(el.parentElement);
    const content = el.parentElement.clientWidth - parseFloat(parent.paddingLeft) - parseFloat(parent.paddingRight);
    const limit = Math.min(w, content > 0 ? content : w);
    if (box.width > limit + 1 || box.height > h) {
      warnings.push(describe(el,'oversized media'));
      if (inject) {
        const scale = Math.min(limit/box.width, (h-2)/box.height);
        changes.push(() => {
          el.style.setProperty('width',box.width*scale+'px','important');
          el.style.setProperty('height',box.height*scale+'px','important');
        });
      }
    }
  }
  changes.forEach(apply => apply());
  const breaks = [];
  for (const el of [document.body, ...document.body.querySelectorAll('*')]) {
    if (el.ownerSVGElement || !el.getClientRects().length) continue;
    const box = el.getBoundingClientRect(), css = getComputedStyle(el);
    if (css.visibility === 'hidden') continue;
    if (['fixed','sticky'].includes(css.position)) warnings.push(describe(el,css.position));
    if ([css.overflowX,css.overflowY].some(v=>['hidden','clip'].includes(v))) warnings.push(describe(el,'overflow hidden'));
    if (Math.abs(box.height-innerHeight)<1 || parseFloat(css.minHeight) === innerHeight) warnings.push(describe(el,'viewport height (100vh)'));
    const excess = Math.max(-box.left, box.right-w, el.clientWidth ? el.scrollWidth-el.clientWidth : 0);
    if (excess > 1) overflow.push({...describe(el,'horizontal overflow px'),px:Math.ceil(excess)});
    if (!inject) continue;
    const short = box.height + parseFloat(css.marginTop) + parseFloat(css.marginBottom) <= h*ratio;
    if (el.matches('.card,.callout,figure,blockquote,table,tr,pre,code,li') || (!short && css.breakInside.startsWith('avoid'))) {
      breaks.push([el,short ? 'avoid' : 'auto']);
    }
  }
  for (const [el,value] of breaks) el.style.setProperty('break-inside',value,'important');
  return {overflow,warnings};
}

(async () => {
  const args = ['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND'];
  const browser = await chromium.launch({args}).catch(error => {
    if (!cfg.chrome || !error.message.includes("Executable doesn't exist")) throw error;
    console.error('Using installed Chrome because bundled Chromium is absent');
    return chromium.launch({args, executablePath:cfg.chrome});
  });
  try {
    const context = await browser.newContext({offline:true,serviceWorkers:'block'});
    const blockedResources = [];
    const page = await load(context, blockedResources);
    const geometry = await page.evaluate(paper,cfg);
    const {w,h,width,height,margins} = geometry;
    await page.setViewportSize({width:Math.round(w),height:Math.round(h)});
    /* resource check */
    /* image check */
    await page.evaluate(() => document.fonts.ready);
    const layout = await page.evaluate(paginate,{...geometry,inject:cfg.inject,ratio:cfg.ratio});
    /* font check */
    await page.pdf({path:cfg.output,width:width+'px',height:height+'px',preferCSSPageSize:true,
      margin:Object.fromEntries(Object.entries(margins).map(([k,v])=>[k,v+'px'])),
      printBackground:true,displayHeaderFooter:cfg.bars,headerTemplate:cfg.header,footerTemplate:cfg.footer,
      outline:cfg.outline,tagged:cfg.tagged});
    {
      /* resource check */
    }
    console.log('LAYOUT:'+JSON.stringify({...layout,margins,printableWidth:w,printableHeight:h}));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode=1; });
