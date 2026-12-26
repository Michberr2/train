#!/usr/bin/env node
// Bakes the n4lu.com logo into nalu_logo_art.py, so the CLI shows the real drawing and not a copy by hand.
// The current nalu_logo_art.py is a later, larger bake with a bolder word; running this replaces it with the site's exact lockup.
// Run: node bake_logo_art.mjs <release checkout of the site> <Inter font file (.woff2 or .ttf)>
// The checkout supplies client/loading/mark.svg (the logo) and Playwright.
import { createRequire } from 'node:module'
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'

const [site, font] = process.argv.slice(2).map(p => resolve(p))
if (!site || !font) throw new Error('usage: node bake_logo_art.mjs <site checkout> <Inter font file>')
const { chromium } = createRequire(site + '/package.json')('playwright')
const mark = readFileSync(site + '/client/loading/mark.svg', 'utf8').match(/ d="([^"]+)"/)[1]

const browser = await chromium.launch()
const page = await browser.newPage()
const art = await page.evaluate(async ({ mark, font }) => {
  const face = new FontFace('Lockup', `url(data:font/woff2;base64,${font})`, { weight: '100 900' })
  document.fonts.add(await face.load())
  const canvas = (w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h; const x = c.getContext('2d', { willReadFrequently: true }); x.fillStyle = '#fff'; x.fillRect(0, 0, w, h); return x }
  // Averages the drawing down to a grid of cols x rows samples. 0 is empty, f is solid.
  const sample = (ctx, cols, rows) => {
    const { width: W, height: H } = ctx.canvas, data = ctx.getImageData(0, 0, W, H).data, out = []
    for (let r = 0; r < rows; r++) {
      let line = ''
      for (let c = 0; c < cols; c++) {
        let sum = 0, n = 0
        for (let y = Math.floor(r * H / rows); y < Math.floor((r + 1) * H / rows); y++) for (let x = Math.floor(c * W / cols); x < Math.floor((c + 1) * W / cols); x++) { sum += 255 - data[(y * W + x) * 4]; n++ }
        line += Math.round(sum / n / 17).toString(16)
      }
      out.push(line)
    }
    return out
  }
  // The lockup from the site's loading screen: mark 1.214em x 1.143em, gap .32em, "Nalu" in Inter 500 at -.055em.
  const lockup = (rows, wordmark) => {
    const S = 24, em = rows * 2 * S / 1.143, H = rows * 2 * S // one cell is S wide and 2S tall
    const probe = canvas(10, 10); probe.font = `500 ${em}px Lockup`; probe.letterSpacing = `${-.055 * em}px`
    const text = probe.measureText('Nalu').width, cols = Math.ceil((1.214 * em + (wordmark ? .32 * em + text : 0)) / S)
    const x = canvas(cols * S, H); x.fillStyle = x.strokeStyle = '#000'
    const k = Math.min(1.214 * em / 151, H / 131)
    x.save(); x.translate((1.214 * em - 151 * k) / 2, (H - 131 * k) / 2); x.scale(k, k); x.translate(8, -22); x.lineWidth = 1.2; const p = new Path2D(mark); x.fill(p); x.stroke(p); x.restore()
    if (wordmark) { x.font = `500 ${em}px Lockup`; x.letterSpacing = `${-.055 * em}px`; x.textBaseline = 'alphabetic'
      const m = x.measureText('Nalu'), up = m.fontBoundingBoxAscent, down = m.fontBoundingBoxDescent; x.fillText('Nalu', 1.534 * em, H / 2 + (up - down) / 2 - .035 * em) }
    return { cols, rows, grid: sample(x, cols * 2, rows * 2) }
  }
  return { LOCKUP: lockup(10, true), LOCKUP_SMALL: lockup(7, true), MARK: lockup(6, false) }
}, { mark, font: readFileSync(font).toString('base64') })
await browser.close()

const quote = lines => '(\n' + lines.map(l => `    "${l}",\n`).join('') + ')'
let py = '"""Baked by bake_logo_art.mjs from the n4lu.com logo. Do not edit by hand.\n\nEvery character is how solid one sample is, 0 to f, with 2x2 samples per terminal cell.\n"""\n'
for (const [name, a] of Object.entries(art)) py += `\n${name} = ${quote(a.grid)}\n`
writeFileSync(new URL('./nalu_logo_art.py', import.meta.url), py)
console.log(Object.entries(art).map(([n, a]) => `${n} ${a.cols}x${a.rows}`).join('  '), py.length, 'bytes')
