# サイト用アイコン(角丸の色地+白い記号)。python3 scripts/icons.py から呼ぶ
# 形:4倍の大きさで描いてから縮小し、線をなめらかにする
import math
from PIL import Image, ImageDraw

def _grad(size, c1, c2):
    g = Image.new('RGBA', (size, size))
    px = g.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * size - 2)
            px[x, y] = tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3)) + (255,)
    return g

def _chart(d, S, w):
    pts = [(0.20, 0.70), (0.40, 0.50), (0.55, 0.60), (0.80, 0.32)]
    pts = [(x * S, y * S) for x, y in pts]
    d.line(pts, fill='white', width=w, joint='curve')
    for p in pts:
        d.ellipse([p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2], fill='white')
    # 矢じり
    tip = pts[-1]; a = math.atan2(pts[-1][1] - pts[-2][1], pts[-1][0] - pts[-2][0]); L = S * 0.13
    for s in (2.5, -2.5):
        d.line([tip, (tip[0] - L * math.cos(a + s / 6), tip[1] - L * math.sin(a + s / 6))], fill='white', width=w)
    d.line([(0.18 * S, 0.80 * S), (0.82 * S, 0.80 * S)], fill=(255, 255, 255, 150), width=w // 2)

def _flask(d, S, w):
    neck_l, neck_r, top, shoulder, bottom = 0.42 * S, 0.58 * S, 0.20 * S, 0.42 * S, 0.80 * S
    body = [(neck_l, top), (neck_l, shoulder), (0.22 * S, bottom), (0.78 * S, bottom), (neck_r, shoulder), (neck_r, top)]
    # 液体(下の台形)
    lv = 0.60 * S
    def xat(y, left):
        t = (y - shoulder) / (bottom - shoulder)
        return (neck_l + (0.22 * S - neck_l) * t) if left else (neck_r + (0.78 * S - neck_r) * t)
    d.polygon([(xat(lv, True), lv), (0.22 * S, bottom), (0.78 * S, bottom), (xat(lv, False), lv)], fill=(255, 255, 255, 200))
    d.line(body, fill='white', width=w, joint='curve')
    d.line([(0.36 * S, top), (0.64 * S, top)], fill='white', width=w)
    for p in body:
        d.ellipse([p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2], fill='white')

def _tag(d, S, w):
    c = [(0.22 * S, 0.22 * S), (0.52 * S, 0.22 * S), (0.80 * S, 0.50 * S), (0.50 * S, 0.80 * S), (0.22 * S, 0.52 * S)]
    d.polygon(c, fill='white')
    r = S * 0.06
    d.ellipse([0.35 * S - r, 0.35 * S - r, 0.35 * S + r, 0.35 * S + r], fill=(0, 0, 0, 0))

def _card(d, S, w):
    x0, y0, x1, y1 = 0.16 * S, 0.28 * S, 0.84 * S, 0.72 * S
    d.rounded_rectangle([x0, y0, x1, y1], radius=S * 0.06, fill='white')
    d.rectangle([x0, 0.37 * S, x1, 0.46 * S], fill=(0, 0, 0, 0))
    d.rounded_rectangle([0.24 * S, 0.54 * S, 0.40 * S, 0.64 * S], radius=S * 0.02, fill=(0, 0, 0, 0))

GLYPHS = {'chart': _chart, 'flask': _flask, 'tag': _tag, 'card': _card}

def make(size, glyph, c1, c2):
    S = size * 4
    bg = _grad(S, c1, c2)
    mask = Image.new('L', (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=S * 0.22, fill=255)
    fg = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    GLYPHS[glyph](ImageDraw.Draw(fg), S, int(S * 0.075))
    # 透明で塗った穴(タグの穴・カードの帯)を色地に戻す
    out = bg.copy()
    out.alpha_composite(fg)
    out.putalpha(mask)
    return out.resize((size, size), Image.LANCZOS)

def write_all(outdir, glyph, c1, c2):
    import os
    os.makedirs(outdir, exist_ok=True)
    make(64, glyph, c1, c2).save(f'{outdir}/favicon-64.png')
    make(192, glyph, c1, c2).save(f'{outdir}/icon-192.png')
    make(512, glyph, c1, c2).save(f'{outdir}/icon-512.png')
    a = make(180, glyph, c1, c2)
    full = Image.new('RGB', a.size, c1); full.paste(a, mask=a.getchannel('A'))
    full.save(f'{outdir}/apple-touch-icon.png')
    make(48, glyph, c1, c2).save(f'{outdir}/favicon.ico', sizes=[(16, 16), (32, 32), (48, 48)])
