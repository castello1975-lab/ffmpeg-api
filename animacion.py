"""Animated Shorts with the channel's three characters: Céntimo (coin),
Nora (detective) and Hucho (piggy bank).

Port of the hand-made C# / System.Drawing prototype (Personajes.cs, Leche.cs)
to pycairo, with generic scenes so a script written by Claude can be rendered
without hand-drawing props for every topic.

Script format (JSON):
{
  "fondo": "super" | "casa",
  "escenas": [
    {"personaje": "centimo" | "nora" | "hucho",
     "texto": "line spoken in this scene",
     "animo": "contento" | "sorpresa" | "preocupado",
     "cartel": "SHORT HEADLINE",               (optional)
     "color": "oro" | "rojo" | "azul" | "verde", (optional)
     "apoyo": {"tipo": "preguntas"}            (optional, one of:)
              {"tipo": "lista", "titulo": "...", "items": ["...", "..."]}
              {"tipo": "pasos", "items": ["...", "..."]}
              {"tipo": "cifra", "valor": "30 %", "texto": "..."}
              {"tipo": "comparar", "izq": {"titulo": "...", "valor": "..."},
                                    "der": {"titulo": "...", "valor": "..."}}
    }, ...
  ]
}
The last scene is always drawn as the channel outro (title card, the three
characters and a follow button).
"""
import json
import math
import os
import re
import subprocess
import wave

import cairo
import numpy as np
import requests

VW, VH, FPS = 1080, 1920, 30
FEET = 1480
FONT = os.environ.get("ANIM_FONT", "Noto Sans")
KOKORO_URL = os.environ.get("KOKORO_URL", "http://kokoro-tts:8880/v1/audio/speech")

VOICES = {0: "em_alex", 1: "ef_dora", 2: "em_santa"}
PITCH = {0: 1.14, 1: 1.0, 2: 0.93}
WHO = {"c": 0, "centimo": 0, "céntimo": 0, "n": 1, "nora": 1, "h": 2, "hucho": 2}
MOODS = {"contento": 0, "contenta": 0, "feliz": 0, "sorpresa": 1, "sorprendido": 1,
         "sorprendida": 1, "preocupado": 2, "preocupada": 2}


def C(h):
    h = h.lstrip("#")
    return (int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, 1.0)


def A(a, c):
    return (c[0], c[1], c[2], a / 255)


INK, WHITE, GOLD = C("#201A2E"), C("#FFFFFF"), C("#F5B82E")
RED, SKY, GREEN = C("#D8344F"), C("#BDE6FA"), C("#47B881")
BADGE_COLORS = {"oro": (GOLD, INK), "rojo": (RED, WHITE), "azul": (SKY, INK), "verde": (C("#2E7D6B"), WHITE)}

g = None  # current cairo.Context
S = dict(talk=-1.0, wave_l=0.0, wave_r=0.0, bob=0.0, tilt=0.0, blink=False, mood=0)


def rad(d):
    return d * math.pi / 180


# ---------------------------------------------------------------- paths
def _take():
    p = g.copy_path()
    g.new_path()
    return p


def ell(cx, cy, rx, ry):
    g.new_path()
    g.save()
    g.translate(cx, cy)
    g.scale(max(rx, 0.01), max(ry, 0.01))
    g.arc(0, 0, 1, 0, 2 * math.pi)
    g.restore()
    g.close_path()
    return _take()


def rnd(x, y, w, h, r):
    d = max(1.0, min(r * 2, min(w, h)))
    rr = d / 2
    g.new_path()
    g.arc(x + w - rr, y + rr, rr, -math.pi / 2, 0)
    g.arc(x + w - rr, y + h - rr, rr, 0, math.pi / 2)
    g.arc(x + rr, y + h - rr, rr, math.pi / 2, math.pi)
    g.arc(x + rr, y + rr, rr, math.pi, 1.5 * math.pi)
    g.close_path()
    return _take()


def _pts(v):
    return [(v[2 * i], v[2 * i + 1]) for i in range(len(v) // 2)]


def poly(*v):
    pts = _pts(v)
    g.new_path()
    g.move_to(*pts[0])
    for p in pts[1:]:
        g.line_to(*p)
    g.close_path()
    return _take()


def _spline(pts, tension, closed):
    """Cardinal spline as GDI+ draws it (AddClosedCurve / DrawCurve)."""
    n = len(pts)
    k = tension / 3.0
    g.move_to(*pts[0])
    segs = n if closed else n - 1
    for i in range(segs):
        p0 = pts[(i - 1) % n] if (closed or i > 0) else pts[0]
        p1 = pts[i % n]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n] if (closed or i + 2 < n) else pts[n - 1]
        g.curve_to(p1[0] + (p2[0] - p0[0]) * k, p1[1] + (p2[1] - p0[1]) * k,
                   p2[0] - (p3[0] - p1[0]) * k, p2[1] - (p3[1] - p1[1]) * k,
                   p2[0], p2[1])


def blob(tension, *v):
    g.new_path()
    _spline(_pts(v), tension, True)
    g.close_path()
    return _take()


# ---------------------------------------------------------------- painting
def flat(p, c):
    g.new_path()
    g.append_path(p)
    g.set_source_rgba(*c)
    g.fill()


def line(p, w, c=None):
    g.new_path()
    g.append_path(p)
    g.set_source_rgba(*(c or INK))
    g.set_line_width(w)
    g.set_line_join(cairo.LINE_JOIN_ROUND)
    g.stroke()


def _crescent(p, dx, dy, c, alpha):
    g.push_group()
    flat(p, c)
    g.set_operator(cairo.OPERATOR_DEST_OUT)
    g.save()
    g.translate(dx, dy)
    flat(p, (0, 0, 0, 1))
    g.restore()
    g.pop_group_to_source()
    g.paint_with_alpha(alpha / 255)


def cel(p, c, depth, ln):
    """Flat fill, darker crescent bottom-right, light rim top-left, outline."""
    flat(p, c)
    _crescent(p, -depth, -depth * 0.75, C("#3A1650"), 58)
    _crescent(p, depth * 0.45, depth * 0.45, WHITE, 70)
    if ln > 0:
        line(p, ln)


def stroke(c, w, x1, y1, x2, y2):
    g.new_path()
    g.move_to(x1, y1)
    g.line_to(x2, y2)
    g.set_source_rgba(*c)
    g.set_line_width(w)
    g.set_line_cap(cairo.LINE_CAP_ROUND)
    g.stroke()


def curve(c, w, *v):
    g.new_path()
    _spline(_pts(v), 0.5, False)
    g.set_source_rgba(*c)
    g.set_line_width(w)
    g.set_line_cap(cairo.LINE_CAP_ROUND)
    g.set_line_join(cairo.LINE_JOIN_ROUND)
    g.stroke()


def limb(c, w, *v):
    curve(INK, w + 13, *v)
    curve(c, w, *v)


def dot(c, x, y, rx, ry):
    flat(ell(x, y, rx, ry), c)


def _font(size):
    g.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    g.set_font_size(max(size, 1))


def measure(s, size):
    _font(size)
    return g.text_extents(s).x_advance


def text(s, cx, cy, size, fill, outline=0, maxw=None):
    if maxw:
        w = measure(s, size)
        if w > maxw:
            size *= maxw / w
    _font(size)
    ext = g.text_extents(s)
    fe = g.font_extents()
    g.new_path()
    g.move_to(cx - ext.x_advance / 2, cy + (fe[0] - fe[1]) / 2)
    g.text_path(s)
    p = _take()
    if outline > 0:
        line(p, outline)
    flat(p, fill)


def wrap(s, size, maxw):
    words, lines, cur = s.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if cur and measure(t, size) > maxw:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def grad(x, y, w, h, a, b):
    lg = cairo.LinearGradient(0, y, 0, y + h)
    lg.add_color_stop_rgba(0, *a)
    lg.add_color_stop_rgba(1, *b)
    g.new_path()
    g.rectangle(x, y, w, h)
    g.set_source(lg)
    g.fill()


def rect(c, x, y, w, h):
    g.new_path()
    g.rectangle(x, y, w, h)
    g.set_source_rgba(*c)
    g.fill()


# ---------------------------------------------------------------- backgrounds (720 x 1040)
def aisle():
    vx = 360
    grad(0, 0, 720, 600, C("#FDEFD6"), C("#F3D6B0"))
    grad(0, 590, 720, 450, C("#C9A58A"), C("#8E6E66"))
    for i in range(-9, 10):
        stroke(A(60, WHITE), 3, vx + i * 22, 590, vx + i * 150, 1045)
    for y in (612, 645, 695, 770, 880, 1030):
        stroke(A(55, WHITE), 3, 0, y, 720, y)
    cel(rnd(250, 345, 220, 248, 10), C("#DDF1FA"), 14, 5)
    for s in range(3):
        stroke(C("#7FA9BF"), 4, 262, 420 + s * 62, 458, 420 + s * 62)
        for k in range(7):
            p = rnd(268 + k * 27, 382 + s * 62, 19, 36, 6)
            flat(p, WHITE)
            line(p, 2.5)
            dot(C("#4C8DF6"), 277.5 + k * 27, 404 + s * 62, 6, 6)
    stroke(C("#7FA9BF"), 5, 360, 352, 360, 590)
    p = rnd(262, 196, 196, 58, 14)
    flat(p, C("#2E7D6B"))
    line(p, 4)
    text("AHORRO", 360, 226, 31, WHITE)
    stroke(INK, 3, 290, 140, 290, 196)
    stroke(INK, 3, 430, 140, 430, 196)
    pal = [C("#E4574C"), C("#F5B82E"), C("#4C8DF6"), C("#47B881"), C("#9B6BD6"), C("#F08A3C")]
    for side in (-1, 1):
        edge = 0 if side < 0 else 720
        inner = vx + side * 128
        cel(poly(edge, 90, inner, 345, inner, 592, edge, 940), C("#9C6B4F"), 10, 5)
        for r in range(4):
            y_out, y_in = 150 + r * 205, 368 + r * 60
            for k in range(9):
                t0, t1 = k / 9.0, (k + 0.78) / 9.0
                x0, x1 = edge + (inner - edge) * t0, edge + (inner - edge) * t1
                b0 = y_out + 130 + (y_in + 44 - y_out - 130) * t0
                b1 = y_out + 130 + (y_in + 44 - y_out - 130) * t1
                h0 = (118 - (k % 3) * 20) * (1 - t0 * 0.72)
                h1 = (118 - (k % 3) * 20) * (1 - t1 * 0.72)
                p = poly(x0, b0 - h0, x1, b1 - h1, x1, b1, x0, b0)
                flat(p, pal[(k + r * 2 + (3 if side > 0 else 0)) % len(pal)])
                line(p, 2.5)
            stroke(C("#5E3B2E"), 11, edge, y_out + 136, inner, y_in + 48)
    for i in range(2):
        w, y = 250 - i * 68, 55 + i * 92
        flat(rnd(vx - w / 2, y, w, 22 - i * 4, 10), C("#FFFBEA"))
    rect(A(38, C("#FFF3DC")), 0, 0, 720, 1040)


def living_room():
    """Generic home background: wall with window and shelf, sofa, wooden floor."""
    grad(0, 0, 720, 610, C("#CFE9E2"), C("#A9D3C8"))
    for x in range(0, 720, 48):
        stroke(A(28, WHITE), 14, x, 0, x, 610)
    # window with a city at dusk
    p = rnd(64, 150, 250, 300, 18)
    flat(p, C("#FFE3B8"))
    g.save()
    g.new_path()
    g.append_path(p)
    g.clip()
    grad(64, 150, 250, 300, C("#FFC98B"), C("#FF9F8A"))
    dot(C("#FFF1C9"), 250, 230, 34, 34)
    for i, (bx, bh) in enumerate([(70, 120), (112, 170), (160, 95), (196, 150), (246, 110), (282, 185)]):
        rect(C("#7C5C8A") if i % 2 else C("#6A4C7C"), bx, 450 - bh, 40, bh)
        for wy in range(int(450 - bh + 14), 440, 26):
            rect(A(150, C("#FFE38A")), bx + 9, wy, 8, 10)
            rect(A(150, C("#FFE38A")), bx + 24, wy, 8, 10)
    g.restore()
    line(p, 7)
    stroke(INK, 7, 189, 150, 189, 450)
    stroke(INK, 7, 64, 300, 314, 300)
    cel(rnd(46, 440, 286, 26, 10), C("#F2E6D8"), 6, 5)
    # shelf with books, a plant and a coin jar
    cel(rnd(420, 210, 250, 22, 8), C("#9C6B4F"), 6, 5)
    cel(rnd(420, 330, 250, 22, 8), C("#9C6B4F"), 6, 5)
    pal = [C("#E4574C"), C("#4C8DF6"), C("#F5B82E"), C("#47B881"), C("#9B6BD6")]
    for i in range(5):
        h = 86 - (i % 2) * 14
        p = rnd(436 + i * 26, 210 - h, 22, h, 4)
        flat(p, pal[i])
        line(p, 3)
    cel(rnd(590, 150, 60, 60, 12), C("#E07A5F"), 6, 4)
    for a in (-40, -10, 20, 50):
        x2, y2 = 620 + math.sin(rad(a)) * 70, 150 - math.cos(rad(a)) * 60
        stroke(C("#2E7D6B"), 16, 620, 150, x2, y2)
    jar = rnd(450, 256, 74, 74, 18)
    flat(jar, A(170, C("#DDF1FA")))
    for i in range(3):
        dot(GOLD, 470 + i * 17, 312 - (i % 2) * 10, 13, 13)
    line(jar, 4)
    cel(rnd(560, 268, 92, 62, 10), C("#F5E6C8"), 6, 4)
    text("€", 606, 300, 40, C("#2E7D6B"))
    # skirting and floor
    rect(C("#F2E6D8"), 0, 590, 720, 22)
    stroke(INK, 4, 0, 590, 720, 590)
    grad(0, 612, 720, 428, C("#D9A574"), C("#A8714C"))
    for i in range(-8, 9):
        stroke(A(70, C("#7A4A2E")), 3, 360 + i * 30, 612, 360 + i * 140, 1045)
    for y in (660, 730, 830, 970):
        stroke(A(40, C("#7A4A2E")), 3, 0, y, 720, y)
    # sofa behind the characters
    cel(rnd(150, 470, 420, 150, 34), C("#E4574C"), 16, 6)
    cel(rnd(120, 540, 90, 120, 26), C("#C9443B"), 10, 6)
    cel(rnd(510, 540, 90, 120, 26), C("#C9443B"), 10, 6)
    cel(rnd(190, 560, 340, 70, 20), C("#F06B5E"), 10, 5)
    dot(A(120, C("#FFF3DC")), 360, 860, 300, 70)
    rect(A(30, C("#FFF3DC")), 0, 0, 720, 1040)


BACKGROUNDS = {"super": aisle, "casa": living_room}


def ground_shadow(x, y, rx):
    dot(A(80, C("#2A1426")), x, y, rx, rx * 0.19)


# ---------------------------------------------------------------- faces
def eyes(gap, y, rx, ry, expr, brow):
    for s in (-1, 1):
        x = s * gap
        k = 1.16 if expr == 1 else 1.0
        if S["blink"]:
            stroke(INK, 10, x - rx * 0.7, y + 4, x + rx * 0.7, y + 4)
        else:
            p = ell(x, y, rx * k, ry * k)
            flat(p, WHITE)
            line(p, 6)
            ir = rx * 0.36 if expr == 1 else rx * 0.56
            dot(INK, x - s * 4, y + (8 if expr == 2 else 3), ir, ir * 1.12)
            dot(WHITE, x - s * 4 + ir * 0.38, y - ir * 0.38, ir * 0.34, ir * 0.34)
        by = y - ry * k - 20
        if expr == 0:
            curve(brow, 11, x - 30, by + 6, x, by - 6, x + 30, by + 6)
        elif expr == 1:
            curve(brow, 11, x - 30, by - 8, x, by - 22, x + 30, by - 8)
        else:
            stroke(brow, 11, x - s * 28, by - 14, x + s * 26, by + 8)


def _clipped(p, fn):
    g.save()
    g.new_path()
    g.append_path(p)
    g.clip()
    fn()
    g.restore()


def mouth(y, expr):
    talk = S["talk"]
    if talk >= 0.08:
        p = ell(0, y + 16, 44 - talk * 10, 7 + talk * 27)
        flat(p, C("#6E1F33"))
        _clipped(p, lambda: dot(C("#F27C86"), 4, y + 22 + talk * 30, 22, 13))
        line(p, 6)
        return
    if talk >= 0 and expr != 2:
        curve(INK, 9, -36, y + 8, 0, y + 24, 36, y + 8)
        return
    if expr == 0:
        g.new_path()
        g.move_to(-52, y - 8)
        g.curve_to(-46, y + 62, 46, y + 62, 52, y - 8)
        g.curve_to(20, y + 8, -20, y + 8, -52, y - 8)
        g.close_path()
        p = _take()
        flat(p, C("#6E1F33"))
        _clipped(p, lambda: dot(C("#F27C86"), 6, y + 42, 30, 20))
        line(p, 6)
    elif expr == 1:
        p = ell(0, y + 18, 24, 32)
        flat(p, C("#6E1F33"))
        line(p, 6)
    else:
        curve(INK, 9, -38, y + 28, -14, y + 10, 8, y + 22, 36, y + 12)


def cheeks(gap, y):
    dot(A(95, C("#F0506A")), -gap, y, 25, 15)
    dot(A(95, C("#F0506A")), gap, y, 25, 15)


def coin_head(expr):
    cel(ell(0, 0, 172, 172), C("#E79A12"), 26, 10)
    cel(ell(-6, -4, 142, 142), C("#FFCB45"), 20, 6)
    for i in range(28):
        a = i * math.pi * 2 / 28
        stroke(A(150, C("#8A5200")), 6, math.cos(a) * 153, math.sin(a) * 153, math.cos(a) * 163, math.sin(a) * 163)
    curve(A(190, WHITE), 14, -108, -50, -84, -96, -34, -120)
    eyes(48, -16, 36, 43, expr, C("#7A4300"))
    cheeks(92, 40)
    mouth(48, expr)


def nora_head(expr):
    cel(blob(0.55, -185, -20, -140, -150, 0, -188, 142, -150, 188, -10, 170, 140, 96, 118, 0, 135, -96, 118, -172, 142), C("#7B2D43"), 26, 10)
    cel(ell(0, 4, 146, 140), C("#E3A276"), 20, 8)
    cel(blob(0.5, -156, -10, -128, -126, 0, -158, 130, -122, 155, -22, 92, -84, 20, -92, -30, -62, -104, -52), C("#8F3650"), 18, 8)
    eyes(52, 6, 32, 38, expr, C("#4A1626"))
    for s in (-1, 1):
        line(ell(s * 52, 8, 49, 51), 9)
    stroke(INK, 9, -6, 2, 6, 2)
    cheeks(100, 62)
    mouth(66, expr)
    dot(GOLD, -148, 62, 15, 15)
    dot(GOLD, 148, 62, 15, 15)


def pig_head(expr):
    for s in (-1, 1):
        cel(blob(0.35, s * 52, -128, s * 168, -196, s * 160, -60), C("#F5799E"), 18, 9)
        flat(blob(0.35, s * 88, -122, s * 148, -158, s * 142, -88), C("#FFB7C9"))
    cel(ell(0, 0, 174, 158), C("#FF93B2"), 28, 10)
    flat(rnd(-46, -146, 92, 17, 8), C("#7A2747"))
    eyes(60, -34, 33, 39, expr, C("#7A2747"))
    cel(ell(0, 40, 66, 47), C("#FFB4C8"), 14, 7)
    dot(C("#8E2F52"), -24, 40, 11, 18)
    dot(C("#8E2F52"), 24, 40, 11, 18)
    cheeks(122, 38)
    g.save()
    g.translate(0, 96)
    g.scale(0.72, 0.72)
    mouth(0, expr)
    g.restore()


def head(who, x, y, s, expr, tilt):
    g.save()
    g.translate(x, y)
    g.rotate(rad(tilt))
    g.scale(s, s)
    (coin_head, nora_head, pig_head)[who](expr)
    g.restore()


def shoe(x, y, c, d):
    cel(blob(0.6, x - 40 * d, y - 26, x + 20 * d, y - 30, x + 62 * d, y + 2, x + 20 * d, y + 18, x - 40 * d, y + 16), c, 10, 8)


def hand(x, y, c):
    cel(ell(x, y, 32, 31), c, 9, 7)


def swing(x, y, degrees):
    g.translate(x, y)
    g.rotate(rad(degrees))
    g.translate(-x, -y)


def poly3(c, *v):
    p = poly(*v)
    flat(p, c)
    line(p, 6)


# ---------------------------------------------------------------- bodies (feet at y = 960)
def centimo():
    ground_shadow(360, 972, 190)
    limb(C("#2B3A67"), 34, 322, 790, 305, 870, 300, 935)
    limb(C("#2B3A67"), 34, 398, 790, 420, 870, 428, 935)
    shoe(296, 944, C("#E4574C"), -1)
    shoe(432, 944, C("#E4574C"), 1)
    cel(blob(0.45, 275, 640, 360, 618, 445, 640, 428, 805, 360, 822, 292, 805), C("#2E9E8F"), 24, 9)
    poly3(C("#E4574C"), 322, 646, 360, 676, 398, 646, 360, 662)
    limb(C("#2E9E8F"), 38, 290, 672, 228, 722, 232, 790)
    hand(232, 800, WHITE)
    g.save()
    swing(432, 672, S["wave_r"])
    limb(C("#2E9E8F"), 38, 432, 672, 522, 646, 540, 560)
    hand(543, 544, WHITE)
    g.restore()
    head(0, 360, 480 + S["bob"], 1.04, S["mood"], -4 + S["tilt"])


def nora():
    ground_shadow(360, 972, 180)
    limb(C("#2A2D4A"), 44, 328, 800, 322, 935)
    limb(C("#2A2D4A"), 44, 392, 800, 402, 935)
    shoe(316, 945, C("#5A3524"), -1)
    shoe(408, 945, C("#5A3524"), 1)
    cel(blob(0.3, 292, 610, 360, 594, 428, 610, 478, 838, 360, 862, 242, 838), C("#E8A93C"), 26, 9)
    stroke(INK, 7, 360, 668, 360, 858)
    poly3(C("#FFD27A"), 302, 614, 360, 690, 318, 700)
    poly3(C("#FFD27A"), 418, 614, 360, 690, 402, 700)
    cel(rnd(262, 738, 196, 28, 12), C("#7B4A24"), 8, 7)
    for i in range(2):
        dot(C("#5A3524"), 340 + i * 40, 800, 10, 10)
    limb(C("#E8A93C"), 42, 302, 644, 244, 722, 262, 792)
    hand(264, 802, C("#E3A276"))
    g.save()
    swing(420, 644, S["wave_r"])
    limb(C("#E8A93C"), 42, 420, 644, 500, 704, 538, 650)
    stroke(INK, 34, 538, 646, 566, 596)
    stroke(C("#7B4A24"), 20, 538, 646, 566, 596)
    p = ell(592, 548, 66, 66)
    flat(p, A(110, C("#BDE8FF")))
    line(p, 25)
    line(p, 13, GOLD)
    curve(A(220, WHITE), 9, 558, 536, 570, 516, 592, 508)
    hand(538, 650, C("#E3A276"))
    g.restore()
    head(1, 360, 468 + S["bob"], 0.98, S["mood"], 4 + S["tilt"])


def hucho():
    ground_shadow(360, 972, 190)
    limb(C("#FF93B2"), 50, 318, 820, 308, 928)
    limb(C("#FF93B2"), 50, 402, 820, 414, 928)
    shoe(300, 944, C("#7A2747"), -1)
    shoe(422, 944, C("#7A2747"), 1)
    tail = (458, 780, 510, 772, 520, 730, 488, 724, 490, 756, 530, 760)
    curve(INK, 22, *tail)
    curve(C("#F5799E"), 10, *tail)
    cel(blob(0.6, 258, 700, 360, 612, 462, 700, 452, 825, 360, 858, 268, 825), C("#FF93B2"), 28, 9)
    cel(blob(0.4, 268, 668, 322, 636, 340, 846, 270, 818), C("#34406E"), 14, 8)
    cel(blob(0.4, 452, 668, 398, 636, 380, 846, 450, 818), C("#34406E"), 14, 8)
    poly3(GOLD, 318, 648, 360, 668, 318, 690)
    poly3(GOLD, 402, 648, 360, 668, 402, 690)
    dot(INK, 360, 668, 15, 15)
    dot(GOLD, 360, 668, 10, 10)
    g.save()
    swing(290, 690, -S["wave_l"])
    limb(C("#34406E"), 40, 290, 690, 224, 726, 214, 660)
    hand(213, 646, C("#FF93B2"))
    limb(C("#34406E"), 40, 430, 690, 500, 740, 484, 802)
    hand(482, 812, C("#FF93B2"))
    cel(ell(206, 580, 46, 46), C("#FFCB45"), 12, 8)
    text("€", 206, 582, 52, C("#8A5200"))
    g.restore()
    head(2, 360, 480 + S["bob"], 1.0, S["mood"], -3 + S["tilt"])


# ---------------------------------------------------------------- animation helpers
def clamp(v):
    return 0.0 if v < 0 else (1.0 if v > 1 else v)


def prog(t, start, length):
    return clamp((t - start) / length)


def back(p):
    if p <= 0:
        return 0.0
    c, q = 1.9, p - 1
    return 1 + (c + 1) * q * q * q + c * q * q


def smooth(p):
    return p * p * (3 - 2 * p)


def pop(cx, cy, k):
    g.save()
    f = max(0.001, k)
    g.translate(cx, cy)
    g.scale(f, f)
    g.translate(-cx, -cy)


def panel(x, y, w, h, fill):
    flat(rnd(x + 12, y + 16, w, h, 38), A(70, C("#2A1426")))
    p = rnd(x, y, w, h, 38)
    flat(p, fill)
    line(p, 9)


def badge(s, t, fill, ink):
    pop(540, 215, back(prog(t, 0.1, 0.4)))
    size = 66
    w = measure(s, size)
    if w > 900:
        size *= 900 / w
        w = 900
    w += 120
    p = rnd(540 - w / 2, 152, w, 126, 63)
    flat(p, fill)
    line(p, 9)
    text(s, 540, 215, size, ink)
    g.restore()


def actor(who, x, s, mood, speaking, mth, t, enter):
    k = back(prog(t, enter, 0.45))
    if k <= 0:
        return
    g.save()
    hop = abs(math.sin(t * 3.4 + who)) * (9 if speaking else 3)
    g.translate(x, FEET)
    g.scale(s * (2 - k), s * k)
    g.translate(-360, -960 - hop)
    S["mood"] = mood
    S["talk"] = mth if speaking else -1
    S["blink"] = ((t + who * 0.9) % 2.8) < 0.12
    S["bob"] = math.sin(t * 3.1 + who * 2) * 6
    S["tilt"] = math.sin(t * 2.1 + who) * (3.5 if speaking else 1.5)
    S["wave_r"] = math.sin(t * (7 if speaking else 2.2) + who) * (9 if speaking else 3)
    S["wave_l"] = math.sin(t * (6 if speaking else 2) + who + 2) * (8 if speaking else 3)
    (centimo, nora, hucho)[who]()
    S.update(talk=-1, mood=0, blink=False, bob=0, tilt=0, wave_l=0, wave_r=0)
    g.restore()


def question(x, y, size, t, at):
    k = back(prog(t, at, 0.4))
    if k <= 0:
        return
    pop(x, y, k)
    g.translate(0, math.sin(t * 4 + x) * 10)
    text("?", x, y, size, GOLD, 18)
    g.restore()


# ---------------------------------------------------------------- generic props
def prop_list(t, dur, title, items):
    items = items[:4]
    pop(780, 640, back(prog(t, 0.2, 0.45)))
    h = 190 + 130 * len(items)
    panel(575, 360, 425, h, WHITE)
    text(title.upper(), 787, 435, 56, INK, maxw=370)
    stroke(GOLD, 10, 650, 495, 925, 495)
    for i, it in enumerate(items):
        y = 580 + i * 130
        p = rnd(608, y - 32, 64, 64, 14)
        flat(p, C("#F4F1FA"))
        line(p, 6)
        lines = wrap(it, 44, 280)[:2]
        size = 44 if len(lines) == 1 else 36
        for j, ln in enumerate(lines):
            text(ln, 830, y + (j - (len(lines) - 1) / 2) * 42, size, INK, maxw=290)
        at = dur * 0.2 + i * min(0.6, dur * 0.55 / max(1, len(items)))
        if t > at:
            pop(640, y, back(prog(t, at, 0.35)))
            stroke(C("#2FB36B"), 18, 620, y - 2, 638, y + 20)
            stroke(C("#2FB36B"), 18, 638, y + 20, 678, y - 34)
            g.restore()
    g.restore()


def prop_steps(t, dur, items):
    items = items[:4]
    h = 90 + 120 * len(items)
    pop(540, 330 + h / 2, back(prog(t, 0.15, 0.45)))
    panel(110, 330, 860, h, C("#FFF7E8"))
    for i, it in enumerate(items):
        at = 0.35 + i * min(0.7, dur * 0.6 / max(1, len(items)))
        k = back(prog(t, at, 0.35))
        if k <= 0:
            continue
        y = 420 + i * 120
        pop(540, y, k)
        p = ell(200, y, 42, 42)
        cel(p, GOLD, 10, 7)
        text(str(i + 1), 200, y, 50, INK)
        text(it, 590, y, 50, INK, maxw=680)
        g.restore()
    g.restore()


def _count_up(value, p):
    m = re.match(r"^([^\d]*)(\d[\d.,]*)(.*)$", value)
    if not m or p >= 1:
        return value
    pre, num, post = m.groups()
    digits = num.replace(".", "").replace(",", "")
    try:
        target = int(digits)
    except ValueError:
        return value
    cur = int(round(target * smooth(p)))
    s = f"{cur:,}".replace(",", ".") if "." in num and "," not in num else str(cur)
    return pre + s + post


def prop_figure(t, dur, value, caption):
    pop(540, 560, back(prog(t, 0.15, 0.45)))
    panel(110, 330, 860, 440, C("#17142A"))
    shown = _count_up(value, prog(t, 0.4, min(1.4, dur * 0.5)))
    text(shown, 540, 500, 170, GOLD, 16, maxw=760)
    for j, ln in enumerate(wrap(caption, 52, 760)[:2]):
        text(ln, 540, 650 + j * 62, 52, WHITE, maxw=780)
    g.restore()


def prop_compare(t, dur, left, right):
    pop(540, 560, back(prog(t, 0.15, 0.45)))
    panel(80, 330, 920, 460, C("#FFF7E8"))
    for i, (side, fill) in enumerate(((left, C("#F8D3D0")), (right, C("#CFEFD9")))):
        k = back(prog(t, 0.45 + i * 0.6, 0.4))
        if k <= 0:
            continue
        x = 300 + i * 480
        pop(x, 560, k)
        p = rnd(x - 190, 380, 380, 360, 30)
        flat(p, fill)
        line(p, 7)
        for j, ln in enumerate(wrap(str(side.get("titulo", "")).upper(), 44, 330)[:2]):
            text(ln, x, 440 + j * 50, 44, INK, maxw=340)
        text(str(side.get("valor", "")), x, 620, 96, RED if i == 0 else C("#1F8A4C"), maxw=340)
        g.restore()
    k = back(prog(t, 0.9, 0.35))
    if k > 0:
        pop(540, 560, k)
        cel(ell(540, 560, 52, 52), GOLD, 10, 7)
        text("VS", 540, 562, 40, INK)
        g.restore()
    g.restore()


# ---------------------------------------------------------------- scenes
def scene(sc, n, last, t, dur, mth):
    who, mood = sc["who"], sc["mood"]
    if n == last:
        pop(540, 390, back(prog(t, 0.1, 0.5)))
        panel(150, 210, 780, 300, C("#17142A"))
        text("EL CÓDIGO", 540, 310, 98, GOLD)
        text("DEL DINERO", 540, 420, 98, WHITE)
        g.restore()
        others = [w for w in (0, 1, 2) if w != who]
        actor(others[0], 215, 0.74, 0, False, 0, t, 0.25)
        actor(others[1], 865, 0.74, 0, False, 0, t, 0.4)
        actor(who, 540, 0.9, mood, True, mth, t, 0.05)
        pop(540, 640, back(prog(t, 1.2, 0.4)) * (1 + 0.05 * math.sin(t * 8)))
        p = rnd(345, 575, 390, 130, 65)
        flat(p, RED)
        line(p, 9)
        text("SEGUIR +", 540, 640, 66, WHITE)
        g.restore()
        return
    if sc["badge"]:
        fill, ink = BADGE_COLORS.get(sc["color"], BADGE_COLORS["oro"])
        badge(sc["badge"], t, fill, ink)
    sup = sc["apoyo"] or {}
    kind = sup.get("tipo")
    if kind == "lista" and sup.get("items"):
        actor(who, 305, 1.12, mood, True, mth, t, 0.05)
        prop_list(t, dur, str(sup.get("titulo", "")), [str(i) for i in sup["items"]])
    elif kind == "pasos" and sup.get("items"):
        prop_steps(t, dur, [str(i) for i in sup["items"]])
        actor(who, 540, 0.92, mood, True, mth, t, 0.1)
    elif kind == "cifra" and sup.get("valor"):
        prop_figure(t, dur, str(sup["valor"]), str(sup.get("texto", "")))
        actor(who, 540, 0.92, mood, True, mth, t, 0.1)
    elif kind == "comparar" and isinstance(sup.get("izq"), dict) and isinstance(sup.get("der"), dict):
        prop_compare(t, dur, sup["izq"], sup["der"])
        actor(who, 540, 0.92, mood, True, mth, t, 0.1)
    else:
        actor(who, 540, 1.5, mood, True, mth, t, 0.05)
        if kind == "preguntas":
            question(165, 640, 190, t, min(1.7, dur * 0.4))
            question(915, 560, 230, t, min(2.0, dur * 0.5))
            question(890, 930, 140, t, min(2.3, dur * 0.6))


def has_panel(sc):
    sup = sc["apoyo"] or {}
    return sup.get("tipo") in ("pasos", "cifra", "comparar")


def captions(txt, t, dur):
    words = txt.split()
    if not words:
        return
    total = sum(len(w) + 2 for w in words)
    speech = max(0.5, dur - 0.4)
    acc, cur = 0.0, len(words) - 1
    for i, w in enumerate(words):
        acc += (len(w) + 2) / total * speech
        if t < acc:
            cur = i
            break
    chunks, one, chars = [], [], 0
    for i, w in enumerate(words):
        if one and (len(one) == 3 or chars + len(w) > 15):
            chunks.append(one)
            one, chars = [], 0
        one.append(i)
        chars += len(w)
    chunks.append(one)
    for ch in chunks:
        if cur not in ch:
            continue
        size, gap = 90.0, 36.0
        tw = sum(measure(words[i].upper(), size) for i in ch) + gap * (len(ch) - 1)
        if tw > 960:
            f = 960 / tw
            size, gap, tw = size * f, gap * f, 960
        x = (VW - tw) / 2
        for i in ch:
            w = words[i].upper()
            ww = measure(w, size)
            text(w, x + ww / 2, 1610, size, GOLD if i == cur else WHITE, 20)
            x += ww + gap


def build_backdrop(name):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, VW, VH)
    global g
    g = cairo.Context(surf)
    g.translate(-126, 0)
    g.scale(1.85, 1.85)
    BACKGROUNDS.get(name, living_room)()
    return surf


def frame(ctx, backdrop, scenes, n, t, dur, mth):
    global g
    g = ctx
    g.identity_matrix()
    z = 1.0 + 0.09 * clamp(t / dur) if n % 2 == 0 else 1.11 - 0.08 * clamp(t / dur)
    pop(540, 800, z)
    g.set_source_surface(backdrop, 0, 0)
    g.paint()
    g.restore()
    last = len(scenes) - 1
    if has_panel(scenes[n]) or n == last:
        rect(A(150 if n == last else 70, C("#17142A")), 0, 0, VW, VH)
    scene(scenes[n], n, last, t, dur, mth)
    captions(scenes[n]["text"], t, dur)
    flash = 1 - prog(t, 0, 0.16)
    if flash > 0 and n > 0:
        rect(A(int(flash * 190), WHITE), 0, 0, VW, VH)


# ---------------------------------------------------------------- script
def parse_script(raw):
    """Accepts the JSON object, or Claude's text with it (code fences allowed)."""
    if isinstance(raw, str):
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            raise ValueError("El guion no contiene JSON")
        data = json.loads(m.group(0))
    else:
        data = raw
    scenes = []
    for e in data.get("escenas", []):
        txt = " ".join(str(e.get("texto", "")).split())
        if not txt:
            continue
        who = WHO.get(str(e.get("personaje", "c")).strip().lower(), 0)
        mood = MOODS.get(str(e.get("animo", "contento")).strip().lower(), 0)
        badge_txt = str(e.get("cartel") or "").strip().upper()[:40]
        apoyo = e.get("apoyo") if isinstance(e.get("apoyo"), dict) else None
        scenes.append(dict(who=who, mood=mood, text=txt, badge=badge_txt,
                           color=str(e.get("color") or "oro").lower(), apoyo=apoyo))
    if len(scenes) < 2:
        raise ValueError("El guion necesita al menos 2 escenas")
    fondo = str(data.get("fondo", "casa")).lower()
    return fondo if fondo in BACKGROUNDS else "casa", scenes[:12]


# ---------------------------------------------------------------- audio
def _dur(path):
    with wave.open(path) as w:
        return w.getnframes() / w.getframerate()


def synth_voice(scene_list, work):
    """One Kokoro clip per scene, pitched per character, trimmed and padded."""
    paths, durs = [], []
    for i, sc in enumerate(scene_list):
        raw = os.path.join(work, f"raw{i}.wav")
        r = requests.post(KOKORO_URL, json={"model": "kokoro", "input": sc["text"],
                                             "voice": VOICES[sc["who"]], "response_format": "wav"}, timeout=180)
        r.raise_for_status()
        with open(raw, "wb") as f:
            f.write(r.content)
        cut = os.path.join(work, f"voz{i}.wav")
        pitch_clip(raw, cut, PITCH[sc["who"]])
        paths.append(cut)
        durs.append(_dur(cut))
    lst = os.path.join(work, "lista.txt")
    with open(lst, "w") as f:
        f.writelines(f"file '{p}'\n" for p in paths)
    voice = os.path.join(work, "voz.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", voice], check=True)
    return voice, durs


def pitch_clip(raw, out, k):
    f = (f"aresample=48000,asetrate=48000*{k},aresample=48000,atempo={1 / k:.4f},"
         "areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
         "silenceremove=start_periods=1:start_threshold=-50dB,apad=pad_dur=0.4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", raw, "-af", f, "-ar", "48000", "-ac", "1",
                    "-c:a", "pcm_s16le", out], check=True)


def mouths(wav_path):
    with wave.open(wav_path) as w:
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float64)
    per = rate // FPS
    frames = len(data) // per + 1
    data = np.pad(data, (0, frames * per - len(data)))
    rms = np.sqrt((data.reshape(frames, per) ** 2).mean(axis=1))
    mx = max(1.0, rms.max())
    return np.clip((rms / (mx * 0.55)) ** 0.8, 0, 1)


SFX = {
    "whoosh": "anoisesrc=d=0.35:c=pink:a=0.6,bandpass=f=1400:width_type=o:w=2,afade=t=in:d=0.12,afade=t=out:st=0.12:d=0.23",
    "pop": "aevalsrc='0.7*sin(2*PI*(420+1600*t)*t)*exp(-t*22)':d=0.18",
    "tick": "aevalsrc='0.6*sin(2*PI*1500*t)*exp(-t*38)':d=0.12",
    "ding": "aevalsrc='0.45*(sin(2*PI*1320*t)+0.5*sin(2*PI*1980*t))*exp(-t*5)':d=0.8",
}


def sound_cues(scene_list, durs):
    cues, start = [], 0.0
    last = len(scene_list) - 1
    for n, (sc, d) in enumerate(zip(scene_list, durs)):
        if n > 0:
            cues.append((start, "whoosh", -12))
        sup = sc["apoyo"] or {}
        if n == last:
            cues += [(start + 0.15, "pop", -10), (start + 1.25, "ding", -9)]
        else:
            if sc["badge"]:
                cues.append((start + 0.15, "pop", -11))
            if sup.get("tipo") == "lista":
                items = (sup.get("items") or [])[:4]
                for i in range(len(items)):
                    cues.append((start + d * 0.2 + i * min(0.6, d * 0.55 / max(1, len(items))), "tick", -8))
            elif sup.get("tipo") == "pasos":
                items = (sup.get("items") or [])[:4]
                for i in range(len(items)):
                    cues.append((start + 0.35 + i * min(0.7, d * 0.6 / max(1, len(items))), "pop", -12))
            elif sup.get("tipo") in ("cifra", "comparar"):
                cues.append((start + 0.2, "pop", -10))
            elif sup.get("tipo") == "preguntas":
                cues += [(start + min(a, d * f), "pop", -13) for a, f in ((1.7, 0.4), (2.0, 0.5), (2.3, 0.6))]
        start += d
    return [c for c in cues if c[0] < start - 0.1]


def mix_audio(voice, scene_list, durs, work):
    cues = sound_cues(scene_list, durs)
    out = os.path.join(work, "mezcla.wav")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", voice]
    graph, labels = [], "[0:a]"
    for n, (at, name, gain) in enumerate(cues, start=1):
        cmd += ["-f", "lavfi", "-i", SFX[name]]
        graph.append(f"[{n}:a]aresample=48000,volume={gain}dB,adelay={int(at * 1000)}:all=1[s{n}]")
        labels += f"[s{n}]"
    graph.append(f"{labels}amix=inputs={len(cues) + 1}:duration=first:normalize=0,"
                 "alimiter=limit=0.84:level=false,aresample=48000[mix]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[mix]", "-ac", "1", "-c:a", "pcm_s16le", out]
    subprocess.run(cmd, check=True)
    return out


# ---------------------------------------------------------------- render
def render_video(fondo, scene_list, voice, durs, output, mixed=None):
    mth = mouths(voice)
    backdrop = build_backdrop(fondo)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, VW, VH)
    ctx = cairo.Context(surf)
    audio = mixed or voice
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{VW}x{VH}",
         "-r", str(FPS), "-i", "-", "-i", audio, "-c:v", "libx264", "-preset", "medium", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-af", "loudnorm=I=-14:TP=-1.5",
         "-ar", "48000", "-shortest", "-movflags", "+faststart", output],
        stdin=subprocess.PIPE)
    total, begin = 0, 0.0
    try:
        for n, d in enumerate(durs):
            end = begin + d
            while total / FPS < end:
                m = float(mth[total]) if total < len(mth) else 0.0
                frame(ctx, backdrop, scene_list, n, total / FPS - begin, d, m)
                surf.flush()
                proc.stdin.write(bytes(surf.get_data()))
                total += 1
            begin = end
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg salió con código {proc.returncode}")
    return total


def render_stills(fondo, scene_list, durs, folder):
    backdrop = build_backdrop(fondo)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, VW, VH)
    ctx = cairo.Context(surf)
    out = []
    for n, d in enumerate(durs):
        frame(ctx, backdrop, scene_list, n, d * 0.84, d, 0.7)
        p = os.path.join(folder, f"escena{n}.png")
        surf.write_to_png(p)
        out.append(p)
    return out


def render_from_script(raw_script, work, output):
    fondo, scene_list = parse_script(raw_script)
    voice, durs = synth_voice(scene_list, work)
    mixed = mix_audio(voice, scene_list, durs, work)
    render_video(fondo, scene_list, voice, durs, output, mixed)
    return output
