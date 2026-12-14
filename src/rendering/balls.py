"""v7 2x-supersampled 3D material ball renderer.

Every contestant is rendered at 2x resolution and downsampled once with `smoothscale` for crisp anti-aliased edges:
- Pre-baked cached 3D spherical Lambertian shading, hue-shifted core shadows, floor-bounce rim lights, and material
  finishes (glossy lacquer, translucent jelly superball, brushed beveled metal, crystalline ice, vinyl, matte, CRT neon).
- Rotating surface art aligned to the true physics body angle so rolling speed & spin read instantly.
- Expressive faces with glossy eye catchlights, clipped curved eyelids, natural blinking, blush cheeks, comic sweat
  drops, Glitch glowing CRT eyes, and Magneto specular visor.
- Crisp white impact hit-flash, feathered contact shadows, and floating live-#1 golden crown.
- Zero legs; retractable event-only arms (flail / splat / victory). Zero physics or determinism changes.
"""
from __future__ import annotations

from functools import lru_cache
import math

import numpy as np
import pygame

from src.characters.roster import Extra, Hero

BLACK = (17, 17, 17)
WHITE = (255, 255, 255)
OUTLINE = 4
GLITCH_CYAN = (0, 245, 255)
GLITCH_CRIMSON = (255, 35, 65)
SS = 2  # 2x supersampling factor

MATERIAL_BY_KEY: dict[str, str] = {
    "bonk": "glossy",
    "pip": "glossy",
    "boing": "jelly",
    "sly": "glossy",
    "grumble": "matte",
    "dash": "ice",
    "magneto": "metal",
    "floater": "vinyl",
    "juggernaut": "metal",
    "glitch": "neon",
    # Season 2+ rookies
    "zap": "glossy",
    "goo": "jelly",
    "frosty": "ice",
    "blaze": "glossy",
    "shadow": "matte",
    "comet": "metal",
    "dummy": "matte",
    "dummy_gold": "metal",
}


def rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def shade(c, k: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(v * k))) for v in c)  # type: ignore[return-value]


def _ink_color(base: tuple[int, int, int], key: str) -> tuple[int, int, int]:
    """Deep saturated colored ink outline (Nintendo/Supercell style instead of flat black)."""
    if key in ("glitch", "juggernaut", "dummy", "dummy_gold"):
        return (18, 22, 32)
    r, g, b = base
    if min(r, g, b) >= 210:  # Floater white beach ball -> deep royal slate ink
        return (28, 42, 68)
    return (max(10, int(r * 0.20)), max(10, int(g * 0.16)), max(14, int(b * 0.22)))


HERO_IRIS: dict[str, tuple[int, int, int]] = {
    "bonk": (185, 62, 12),
    "pip": (195, 118, 8),
    "boing": (215, 28, 120),
    "sly": (18, 148, 72),
    "grumble": (28, 92, 165),
    "dash": (0, 162, 218),
    "magneto": (122, 52, 182),
    "floater": (48, 152, 228),
    "juggernaut": (235, 92, 28),
    "zap": (218, 142, 12),
    "goo": (36, 158, 48),
    "frosty": (42, 158, 224),
    "blaze": (232, 62, 18),
    "shadow": (148, 48, 228),
    "comet": (188, 98, 48),
}


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return (
        int(a[0] + (b[0] - a[0]) * k),
        int(a[1] + (b[1] - a[1]) * k),
        int(a[2] + (b[2] - a[2]) * k),
    )


def _rot(cx: float, cy: float, d: float, a: float) -> tuple[float, float]:
    return cx + math.cos(a) * d, cy + math.sin(a) * d


def _rgba_surface(arr: np.ndarray) -> pygame.Surface:
    """Convert contiguous (H, W, 4) uint8 array to an independent SRCALPHA Surface (headless-safe)."""
    h, w, _ = arr.shape
    return pygame.image.frombuffer(np.ascontiguousarray(arr).tobytes(), (w, h), "RGBA").copy()


def _round_line(s: pygame.Surface, col, a: tuple[float, float], b: tuple[float, float], w: int) -> None:
    w = max(1, int(w))
    pygame.draw.line(s, col, a, b, w)
    rad = max(1.0, w * 0.5)
    pygame.draw.circle(s, col, a, rad)
    pygame.draw.circle(s, col, b, rad)


def _round_lines(s: pygame.Surface, col, pts: list[tuple[float, float]], w: int) -> None:
    if len(pts) < 2:
        return
    w = max(1, int(w))
    pygame.draw.lines(s, col, False, pts, w)
    rad = max(1.0, w * 0.5)
    for p in pts:
        pygame.draw.circle(s, col, p, rad)


def _poly_pts(cx: float, cy: float, shape: str, w: float, h: float, th: float) -> list[tuple[float, float]] | None:
    """Silhouette polygon in screen space (y-down), rotated by the body angle th (radians)."""
    if shape == "oval":
        pts = [(math.cos(a) * w, math.sin(a) * h) for a in (i * math.pi / 18 for i in range(36))]
    elif shape == "hexagon":
        pts = []
        for i in range(6):  # chamfered hexagon
            a0, a1 = 2 * math.pi * i / 6, 2 * math.pi * (i + 1) / 6
            for k in (0.12, 0.88):
                x0, y0 = math.cos(a0) * w, math.sin(a0) * w
                x1, y1 = math.cos(a1) * w, math.sin(a1) * w
                pts.append((x0 + (x1 - x0) * k, y0 + (y1 - y0) * k))
    elif shape == "square":
        c = w * 0.32  # heavy chamfer so the cube reads as tumbling iron
        pts = [(-w + c, -w), (w - c, -w), (w, -w + c), (w, w - c), (w - c, w), (-w + c, w), (-w, w - c), (-w, -w + c)]
    else:
        return None
    ca, sa = math.cos(th), math.sin(th)
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in pts]


def _silhouette(surf: pygame.Surface, cx: float, cy: float, shape: str, w: float, h: float, th: float,
                col, grow: float = 0.0, width: int = 0) -> None:
    if shape in ("circle", "cloud"):
        pygame.draw.circle(surf, col, (cx, cy), max(1.0, w + grow), width)
    else:
        pts = _poly_pts(cx, cy, shape, max(1.0, w + grow), max(1.0, h + grow), th)
        if pts:
            pygame.draw.polygon(surf, col, pts, width)


# ------------------------------------------------------------------------------------------------ cached 3D shading
def _shadow_palette(base: tuple[int, int, int], material: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Returns (hue-shifted deep shadow RGB, luminous floor-bounce rim RGB)."""
    r, g, b = base
    if material == "neon":
        return (5, 5, 14), (r, g, b)
    if material == "ice":
        return (18, 86, 158), (205, 252, 255)
    if min(r, g, b) >= 210:  # white / Floater
        return (108, 144, 198), (255, 255, 255)
    # Hue-shifted shadow (warmer hues shade deeper crimson/amber; cooler hues shade deeper indigo)
    sr = int(r * (0.46 if r > b + 20 else 0.22))
    sg = int(g * 0.25)
    sb = int(b * (0.50 if b >= r else 0.22) + (18 if r + g + b < 380 else 10))
    sh = (min(255, sr), min(255, sg), min(255, sb))
    rim = _mix(base, (240, 248, 255), 0.62)
    return sh, rim


@lru_cache(maxsize=256)
def _shade_layers(rad_bucket: int, material: str, base: tuple[int, int, int]) -> tuple[pygame.Surface, pygame.Surface]:
    """Pre-baked 3D spherical (shadow_rim_surf, specular_surf) at diameter = 2 * rad_bucket."""
    d = max(16, int(rad_bucket) * 2)
    ys, xs = np.mgrid[0:d, 0:d]
    nx = (xs + 0.5) / d * 2.0 - 1.0
    ny = (ys + 0.5) / d * 2.0 - 1.0
    r2 = nx * nx + ny * ny
    rad = np.sqrt(np.clip(r2, 0.0, 2.0))
    nz = np.sqrt(np.clip(1.0 - r2, 0.0, 1.0))

    # Key light from upper-left-front (normalized)
    lx, ly, lz = -0.48, -0.56, 0.675
    ndotl = nx * lx + ny * ly + nz * lz

    # Half-vector for Blinn-Phong glossy specular
    hx, hy, hz = -0.262, -0.306, 0.915
    ndoth = np.clip(nx * hx + ny * hy + nz * hz, 0.0, 1.0)

    sh_col, rim_col = _shadow_palette(base, material)

    # 1) Core shadow + edge ambient occlusion + floor-bounce rim light
    sh_rgba = np.zeros((d, d, 4), dtype=np.uint8)
    # Smooth terminator below ndotl = 0.58
    term = np.clip((0.58 - ndotl) / 1.18, 0.0, 1.0) ** 1.35
    edge_ao = np.clip((rad - 0.76) / 0.24, 0.0, 1.0) ** 1.6

    if material == "glossy":
        sh_a = np.clip(term * 145.0 + edge_ao * 58.0, 0.0, 182.0)
    elif material == "jelly":
        sh_a = np.clip(term * 115.0 + edge_ao * 105.0, 0.0, 185.0)
    elif material == "metal":
        sh_a = np.clip(term * 168.0 + edge_ao * 72.0, 0.0, 200.0)
    elif material == "ice":
        sh_a = np.clip(term * 105.0 + edge_ao * 48.0, 0.0, 145.0)
    elif material == "vinyl":
        sh_a = np.clip(term * 112.0 + edge_ao * 42.0, 0.0, 142.0)
    elif material == "neon":
        sh_a = np.clip(term * 80.0, 0.0, 95.0)
    else:  # matte
        sh_a = np.clip(term * 135.0 + edge_ao * 52.0, 0.0, 172.0)

    sh_rgba[..., 0] = sh_col[0]
    sh_rgba[..., 1] = sh_col[1]
    sh_rgba[..., 2] = sh_col[2]
    sh_rgba[..., 3] = sh_a.astype(np.uint8)

    # 2) Specular + rim bounce + subsurface / metallic / neon lighting layer
    sp_rgba = np.zeros((d, d, 4), dtype=np.uint8)
    sp_r = np.full((d, d), 255.0, dtype=np.float32)
    sp_g = np.full((d, d), 255.0, dtype=np.float32)
    sp_b = np.full((d, d), 255.0, dtype=np.float32)
    sp_a = np.zeros((d, d), dtype=np.float32)

    # Bottom-right floor-bounce rim crescent (separates shadow side from dark ink outline)
    rim_ring = np.clip((rad - 0.72) / 0.20, 0.0, 1.0) * np.clip((1.0 - rad) / 0.11, 0.0, 1.0)
    rim_dir = np.clip((nx * 0.62 + ny * 0.78 - 0.20) / 0.80, 0.0, 1.0)
    rim = (rim_ring ** 1.15) * (rim_dir ** 1.35)

    # Upper-left subtle inner catch rim
    top_rim = np.clip((rad - 0.80) / 0.14, 0.0, 1.0) * np.clip((1.0 - rad) / 0.08, 0.0, 1.0) * np.clip(
        (-nx * 0.62 - ny * 0.78 - 0.15) / 0.85, 0.0, 1.0
    )

    def _add_light(weight: np.ndarray, col: tuple[int, int, int], max_a: float) -> None:
        nonlocal sp_r, sp_g, sp_b, sp_a
        a_new = np.clip(weight * max_a, 0.0, 255.0)
        tot = np.maximum(1e-4, sp_a + a_new)
        sp_r = (sp_r * sp_a + col[0] * a_new) / tot
        sp_g = (sp_g * sp_a + col[1] * a_new) / tot
        sp_b = (sp_b * sp_a + col[2] * a_new) / tot
        sp_a = np.clip(sp_a + a_new * (1.0 - sp_a / 255.0), 0.0, 255.0)

    if material == "glossy":
        # Studio softbox window reflection (curved crescent window on upper-left) + crisp pinpoint glint + bounce rim
        _add_light(ndoth ** 4.2, (255, 255, 255), 58.0)
        # Curved softbox window strip along upper-left sphere curvature
        ang_w = np.arctan2(ny, nx)
        win_rad = np.clip((rad - 0.34) / 0.14, 0.0, 1.0) * np.clip((0.78 - rad) / 0.12, 0.0, 1.0)
        win_arc = np.clip((0.52 - np.abs(ang_w + 2.38)) / 0.16, 0.0, 1.0)
        softbox = (win_rad ** 1.1) * (win_arc ** 1.2)
        _add_light(softbox, (255, 255, 255), 215.0)
        glint = np.exp(-((nx + 0.14) ** 2 + (ny + 0.56) ** 2) / 0.011)
        _add_light(glint, (255, 255, 255), 230.0)
        _add_light(rim, rim_col, 165.0)
        _add_light(top_rim, (255, 255, 255), 145.0)
    elif material == "jelly":
        # Translucent subsurface inner glow + twin studio bubble speculars
        sub = np.exp(-((nx - 0.16) ** 2 + (ny - 0.22) ** 2) / 0.26) * np.clip(1.0 - rad * 0.80, 0.0, 1.0)
        _add_light(sub, _mix(base, (255, 245, 255), 0.78), 155.0)
        ang_w = np.arctan2(ny, nx)
        win_rad = np.clip((rad - 0.36) / 0.12, 0.0, 1.0) * np.clip((0.76 - rad) / 0.10, 0.0, 1.0)
        win_arc = np.clip((0.46 - np.abs(ang_w + 2.38)) / 0.14, 0.0, 1.0)
        _add_light(win_rad * win_arc, (255, 255, 255), 230.0)
        glint = np.exp(-((nx + 0.16) ** 2 + (ny + 0.54) ** 2) / 0.010)
        _add_light(glint, (255, 255, 255), 240.0)
        _add_light(rim, rim_col, 170.0)
        _add_light(top_rim, (255, 255, 255), 140.0)
    elif material == "metal":
        # Brushed diagonal steel sheen band + secondary warm metal bounce + crisp rim reflection
        band = np.exp(-((nx * 0.72 + ny * 0.69 + 0.26) ** 2) / 0.048) * np.clip(1.08 - rad * 0.40, 0.0, 1.0)
        _add_light(band, (242, 248, 255), 142.0)
        band2 = np.exp(-((nx * 0.72 + ny * 0.69 - 0.34) ** 2) / 0.016) * np.clip(1.0 - rad * 0.50, 0.0, 1.0)
        _add_light(band2, rim_col, 92.0)
        _add_light(ndoth ** 16, (255, 255, 255), 185.0)
        _add_light(rim, rim_col, 180.0)
        _add_light(top_rim, (248, 252, 255), 175.0)
    elif material == "ice":
        # Inner icy luminescence + crisp frosty rim + faceted specular diamond
        core = np.exp(-(nx * nx + ny * ny) / 0.36)
        _add_light(core, (215, 253, 255), 95.0)
        gloss = np.clip((ndoth ** 16 - 0.14) / 0.50, 0.0, 1.0)
        _add_light(gloss, (255, 255, 255), 230.0)
        _add_light(rim, (205, 253, 255), 190.0)
        _add_light(top_rim, (255, 255, 255), 195.0)
    elif material == "vinyl":
        # Inflated glossy beach ball: curved softbox window + wide vinyl wrap + clean bounce rim
        _add_light(ndoth ** 6.8, (255, 255, 255), 135.0)
        ang_w = np.arctan2(ny, nx)
        win_rad = np.clip((rad - 0.38) / 0.14, 0.0, 1.0) * np.clip((0.76 - rad) / 0.12, 0.0, 1.0)
        win_arc = np.clip((0.44 - np.abs(ang_w + 2.38)) / 0.14, 0.0, 1.0)
        _add_light(win_rad * win_arc, (255, 255, 255), 205.0)
        _add_light(rim, (255, 255, 255), 145.0)
    elif material == "neon":
        # Emissive CRT glass orb: glowing colored inner edge + crisp glass window reflection
        neon_ring = np.clip((rad - 0.62) / 0.32, 0.0, 1.0) ** 1.35
        _add_light(neon_ring, base, 195.0)
        ang_w = np.arctan2(ny, nx)
        win_rad = np.clip((rad - 0.36) / 0.14, 0.0, 1.0) * np.clip((0.76 - rad) / 0.12, 0.0, 1.0)
        win_arc = np.clip((0.46 - np.abs(ang_w + 2.38)) / 0.15, 0.0, 1.0)
        _add_light(win_rad * win_arc, (255, 255, 255), 215.0)
        glint = np.exp(-((nx + 0.16) ** 2 + (ny + 0.54) ** 2) / 0.012)
        _add_light(glint, (255, 255, 255), 225.0)
    else:  # matte (Grumble velcro / Shadow / dummy)
        _add_light(np.clip(ndotl, 0.0, 1.0) ** 2.4, (255, 255, 255), 72.0)
        _add_light(rim, rim_col, 118.0)

    sp_rgba[..., 0] = np.clip(sp_r, 0, 255).astype(np.uint8)
    sp_rgba[..., 1] = np.clip(sp_g, 0, 255).astype(np.uint8)
    sp_rgba[..., 2] = np.clip(sp_b, 0, 255).astype(np.uint8)
    sp_rgba[..., 3] = np.clip(sp_a, 0, 255).astype(np.uint8)

    return _rgba_surface(sh_rgba), _rgba_surface(sp_rgba)


# ------------------------------------------------------------------------------------------------ shadows & crown
@lru_cache(maxsize=128)
def _shadow_surface(w_bucket: int, h_bucket: int, alpha: int) -> pygame.Surface:
    w = max(8, w_bucket)
    h = max(4, h_bucket)
    ys, xs = np.mgrid[0:h, 0:w]
    nx = (xs + 0.5) / w * 2.0 - 1.0
    ny = (ys + 0.5) / h * 2.0 - 1.0
    d = np.sqrt(nx * nx + ny * ny)
    # Soft Gaussian-like feathered falloff
    falloff = np.clip(1.0 - d, 0.0, 1.0) ** 1.55
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[..., 0] = 10
    arr[..., 1] = 16
    arr[..., 2] = 32
    arr[..., 3] = np.clip(falloff * alpha, 0, 255).astype(np.uint8)
    return _rgba_surface(arr)


def draw_shadow(frame: pygame.Surface, pos: tuple[float, float], rx: float, ry: float, alpha: int = 88) -> None:
    """Feathered soft contact/drop shadow (cached)."""
    wb = max(8, int(round(rx * 2 / 4.0)) * 4)
    hb = max(4, int(round(ry * 2 / 4.0)) * 4)
    ab = max(8, int(round(alpha / 8.0)) * 8)
    s = _shadow_surface(wb, hb, ab)
    frame.blit(s, s.get_rect(center=(int(pos[0]), int(pos[1]))))


@lru_cache(maxsize=32)
def _crown_surface(size_bucket: int) -> pygame.Surface:
    """2x-supersampled golden floating crown for the live #1 race leader."""
    w = max(20, size_bucket)
    h = int(w * 0.72)
    w2, h2 = w * SS, h * SS
    s = pygame.Surface((w2, h2), pygame.SRCALPHA)
    pad = max(4, int(w2 * 0.10))
    x0, x1 = pad, w2 - pad
    y_bot = h2 - pad
    y_mid = int(h2 * 0.52)
    y_top = pad
    xm = w2 / 2
    pts = [
        (x0 + (x1 - x0) * 0.08, y_bot),
        (x0, y_top + (y_bot - y_top) * 0.24),
        (x0 + (x1 - x0) * 0.27, y_mid),
        (xm, y_top),
        (x1 - (x1 - x0) * 0.27, y_mid),
        (x1, y_top + (y_bot - y_top) * 0.24),
        (x1 - (x1 - x0) * 0.08, y_bot),
    ]
    ow = max(4, int(w2 * 0.09))
    pygame.draw.polygon(s, BLACK, pts)
    pygame.draw.polygon(s, BLACK, pts, ow)
    pygame.draw.polygon(s, (255, 206, 28), pts)
    # Bright gold upper sheen + deeper base band
    band = [
        (x0 + (x1 - x0) * 0.09, y_bot - (y_bot - y_mid) * 0.34),
        (x1 - (x1 - x0) * 0.09, y_bot - (y_bot - y_mid) * 0.34),
        (x1 - (x1 - x0) * 0.08, y_bot),
        (x0 + (x1 - x0) * 0.08, y_bot),
    ]
    pygame.draw.polygon(s, (232, 148, 12), band)
    pygame.draw.polygon(s, BLACK, pts, max(3, int(ow * 0.65)))
    # Center ruby jewel + tip pearls
    jr = max(3, int(w2 * 0.065))
    pygame.draw.circle(s, BLACK, (int(xm), int(y_bot - (y_bot - y_mid) * 0.58)), jr + 2)
    pygame.draw.circle(s, (245, 48, 72), (int(xm), int(y_bot - (y_bot - y_mid) * 0.58)), jr)
    pygame.draw.circle(s, (255, 225, 230), (int(xm - jr * 0.25), int(y_bot - (y_bot - y_mid) * 0.58 - jr * 0.25)), max(1, jr // 3))
    for tip in (pts[1], pts[3], pts[5]):
        pygame.draw.circle(s, BLACK, tip, max(3, int(w2 * 0.065)) + 2)
        pygame.draw.circle(s, (255, 246, 175), tip, max(3, int(w2 * 0.065)))
    return pygame.transform.smoothscale(s, (w, h))


def draw_leader_crown(frame: pygame.Surface, x: float, y: float, zoom: float, t: float) -> None:
    sz = max(20, int(round(34 * max(0.7, min(1.8, zoom)) / 4.0)) * 4)
    bob = math.sin(t * 7.0) * 3.0 * zoom
    c = _crown_surface(sz)
    frame.blit(c, c.get_rect(midbottom=(int(x), int(y + bob))))


# ------------------------------------------------------------------------------------------------ surface art (at 2x)
def _pattern(s: pygame.Surface, key: str, cx: float, cy: float, r: float, th: float, t: float, phase: str = "") -> None:
    """Surface geometry rotating with the body so rolling speed and spin direction read instantly (drawn at 2x)."""
    if key == "bonk":  # glossy bowling ball: subtle swirl ribbon + 3 beveled finger holes
        swirl = [_rot(cx, cy, r * (0.35 + 0.55 * u / 12), th + 2.4 + u * 0.24) for u in range(13)]
        _round_lines(s, (255, 168, 52, 130), swirl, max(3, int(r * 0.16)))
        for k, off in enumerate((-0.44, 0.0, 0.44)):
            d = r * (0.43 if k != 1 else 0.59)
            p = _rot(cx, cy, d, th + off)
            hr = r * 0.125
            # Outer lip bevel highlight (bottom-right of recess) + deep cavity
            pygame.draw.circle(s, (255, 178, 86), (p[0] + hr * 0.16, p[1] + hr * 0.16), hr * 1.06)
            pygame.draw.circle(s, (62, 24, 4), p, hr)
            pygame.draw.circle(s, (34, 12, 2), (p[0] - hr * 0.12, p[1] - hr * 0.12), hr * 0.72)
            pygame.draw.circle(s, (42, 16, 4), p, hr, max(2, int(r * 0.03)))
    elif key == "pip":  # tournament ping-pong seam + 3-star emblem
        a, b = _rot(cx, cy, r * 1.05, th), _rot(cx, cy, r * 1.05, th + math.pi)
        pygame.draw.line(s, (230, 170, 0), a, b, max(4, int(r * 0.20)))
        pygame.draw.line(s, WHITE, a, b, max(2, int(r * 0.12)))
        for j in (-1, 0, 1):
            p = _rot(cx, cy, r * 0.52, th + math.pi / 2 + j * 0.34)
            _star(s, p, r * 0.11, col=(255, 128, 0), outline=False)
    elif key == "boing":  # translucent superball: glowing inner bubbles + 3 layered swirl bands
        pygame.draw.circle(s, (255, 145, 205, 130), (cx, cy), r * 0.50)
        for k in range(3):
            pts = [_rot(cx, cy, r * (0.14 + 0.84 * u / 12), th + k * 2 * math.pi / 3 + u * 0.30) for u in range(13)]
            _round_lines(s, (220, 26, 126), pts, max(3, int(r * 0.17)))
            _round_lines(s, (255, 198, 232), pts, max(2, int(r * 0.09)))
        for k, (dist_k, rad_k) in enumerate(((0.42, 0.085), (0.62, 0.065), (0.34, 0.055))):
            bp = _rot(cx, cy, r * dist_k, th * 0.7 + k * 2.15 + 0.5)
            pygame.draw.circle(s, (255, 232, 246, 175), bp, r * rad_k)
            pygame.draw.circle(s, (255, 255, 255, 235), (bp[0] - r * rad_k * 0.25, bp[1] - r * rad_k * 0.25), max(1.5, r * rad_k * 0.35))
    elif key == "sly":  # billiard ball: crisp ivory stripe + gold trim + cue disc
        hw = r * 0.35
        ca, sa = math.cos(th), math.sin(th)
        band = [(cx + x * ca - y * sa, cy + x * sa + y * ca)
                for x, y in ((-r * 1.25, -hw), (r * 1.25, -hw), (r * 1.25, hw), (-r * 1.25, hw))]
        pygame.draw.polygon(s, (252, 250, 242), band)
        for side in (-1, 1):
            p0 = (cx + (-r * 1.25) * ca - (side * hw) * sa, cy + (-r * 1.25) * sa + (side * hw) * ca)
            p1 = (cx + (r * 1.25) * ca - (side * hw) * sa, cy + (r * 1.25) * sa + (side * hw) * ca)
            pygame.draw.line(s, (20, 125, 65), p0, p1, max(2, int(r * 0.05)))
        p = _rot(cx, cy, r * 0.55, th)
        pygame.draw.circle(s, (22, 110, 58), p, r * 0.27)
        pygame.draw.circle(s, WHITE, p, r * 0.24)
        pygame.draw.circle(s, (28, 32, 36), p, r * 0.24, max(2, int(r * 0.045)))
        pygame.draw.circle(s, (28, 32, 36), p, r * 0.08)
    elif key == "grumble":  # sticky velcro grip nubs with 2-tone depth
        for k in range(12):
            p = _rot(cx, cy, r * 0.84, th + k * math.pi / 6)
            pygame.draw.circle(s, (16, 62, 108), p, r * 0.12)
            pygame.draw.circle(s, (78, 162, 224), (p[0] - r * 0.02, p[1] - r * 0.02), r * 0.055)
        for k in range(6):
            p = _rot(cx, cy, r * 0.54, th + k * math.pi / 3 + 0.3)
            pygame.draw.circle(s, (22, 76, 128), p, r * 0.085)
            pygame.draw.circle(s, (92, 178, 236), (p[0] - r * 0.015, p[1] - r * 0.015), r * 0.04)
    elif key == "dash":  # translucent crystalline ice-puck facets
        for off in (-0.52, 0.0, 0.52):
            a, b = _rot(cx, cy, r * 1.15, th + off + 0.32), _rot(cx, cy, r * 1.15, th + off + math.pi - 0.32)
            pygame.draw.line(s, (140, 245, 255), a, b, max(3, int(r * 0.11)))
            pygame.draw.line(s, (235, 255, 255), a, b, max(1, int(r * 0.045)))
        pygame.draw.ellipse(s, (215, 254, 255), (cx - r * 0.92, cy - r * 0.52, r * 1.84, r * 1.04), max(2, int(r * 0.07)))
    elif key == "magneto":  # machined anodized hex plate + N/S polarity accents + recessed rivets + electric glint
        outer_bevel = _poly_pts(cx, cy, "hexagon", r * 0.88, r * 0.88, th)
        if outer_bevel:
            pygame.draw.polygon(s, (192, 138, 234), outer_bevel, max(2, int(r * 0.07)))
        inner = _poly_pts(cx, cy, "hexagon", r * 0.60, r * 0.60, th)
        if inner:
            pygame.draw.polygon(s, (124, 68, 158), inner)
            pygame.draw.polygon(s, (62, 24, 92), inner, max(3, int(r * 0.07)))
        for i in range(6):
            p = _rot(cx, cy, r * 0.80, th + i * math.pi / 3 + math.pi / 6)
            br = r * 0.088
            pygame.draw.circle(s, (54, 22, 82), p, br)
            bolt_col = (255, 78, 92) if i in (0, 1) else ((72, 198, 255) if i in (3, 4) else (228, 236, 252))
            pygame.draw.circle(s, bolt_col, (p[0] - br * 0.12, p[1] - br * 0.12), br * 0.72)
        if int(t * 6) % 5 == 0:
            p = _rot(cx, cy, r * 0.72, th + 1.0)
            gl = r * 0.18
            _round_line(s, (110, 255, 255), (p[0] - gl, p[1]), (p[0] + gl, p[1]), max(2, int(r * 0.06)))
            _round_line(s, (110, 255, 255), (p[0], p[1] - gl), (p[0], p[1] + gl), max(2, int(r * 0.06)))
    elif key == "floater":  # vivid 6-panel inflated beach ball + crisp seam lines + glossy center valve
        cols = ((252, 253, 255), (255, 92, 122), (252, 253, 255), (56, 192, 255), (252, 253, 255), (255, 214, 48))
        for k in range(6):
            a0 = th + k * math.pi / 3
            pts = [(cx, cy)] + [_rot(cx, cy, r * 1.25, a0 + u * (math.pi / 3) / 8) for u in range(9)]
            pygame.draw.polygon(s, cols[k], pts)
            pygame.draw.line(s, (165, 178, 198), (cx, cy), _rot(cx, cy, r * 1.1, a0), max(2, int(r * 0.04)))
        pygame.draw.circle(s, (170, 182, 200), (cx, cy), r * 0.19)
        pygame.draw.circle(s, WHITE, (cx, cy), r * 0.15)
    elif key == "juggernaut":  # heavy beveled iron plate + hazard stripes + 3D domed rivets
        bevel = _poly_pts(cx, cy, "square", r * 0.86, r * 0.86, th)
        if bevel:
            pygame.draw.polygon(s, (148, 164, 182), bevel, max(3, int(r * 0.08)))
        for i in range(4):
            a = th + math.pi / 4 + i * math.pi / 2
            corner = _rot(cx, cy, r * 1.05, a)
            if i % 2 == 0:
                for j in range(3):
                    p0 = _rot(corner[0], corner[1], r * (0.18 + j * 0.16), a + math.pi + 0.8)
                    p1 = _rot(corner[0], corner[1], r * (0.18 + j * 0.16), a + math.pi - 0.8)
                    pygame.draw.line(s, (255, 204, 16) if j % 2 == 0 else (24, 26, 30), p0, p1, max(4, int(r * 0.13)))
            rp = _rot(cx, cy, r * 0.62, a)
            rr = r * 0.095
            pygame.draw.circle(s, (26, 30, 36), (rp[0] + rr * 0.15, rp[1] + rr * 0.15), rr * 1.05)
            pygame.draw.circle(s, (166, 178, 192), rp, rr)
            pygame.draw.circle(s, (230, 238, 248), (rp[0] - rr * 0.25, rp[1] - rr * 0.25), rr * 0.36)
    elif key == "glitch":  # CRT scanlines + digital glitch blocks (Cyan FEATHER / Crimson LEAD)
        neon = GLITCH_CRIMSON if phase == "LEAD" else GLITCH_CYAN
        for k in range(-4, 5):
            a, b = _rot(cx, cy, r * 1.1, th + k * 0.16 - math.pi / 2), _rot(cx, cy, r * 1.1, th - k * 0.16 + math.pi / 2)
            pygame.draw.line(s, (*shade(neon, 0.55), 185), a, b, max(2, int(r * 0.055)))
        # Animated floating pixel data blocks
        tick = int(t * 9)
        for j in range(3):
            ba = th + ((tick * 1.7 + j * 2.1) % 6.28)
            bp = _rot(cx, cy, r * (0.45 + 0.24 * (j % 2)), ba)
            bw, bh = max(4, int(r * 0.22)), max(3, int(r * 0.10))
            pygame.draw.rect(s, (*neon, 195), (int(bp[0] - bw / 2), int(bp[1] - bh / 2), bw, bh))
    elif key == "zap":  # electric ball: glowing lightning bolt
        pts = [_rot(cx, cy, r * d, th + a) for d, a in ((0.95, -1.9), (0.15, -0.25), (0.45, 0.35), (0.95, 1.6),
                                                        (0.1, 2.6), (0.4, 3.1))]
        _round_lines(s, (255, 255, 255), pts, max(4, int(r * 0.18)))
        _round_lines(s, (40, 40, 68), pts, max(2, int(r * 0.06)))
    elif key == "goo":  # slime ball: glossy translucent bubbles + drips
        for k in range(5):
            p = _rot(cx, cy, r * (0.35 + 0.12 * (k % 3)), th + k * 1.26)
            br = r * (0.11 + 0.04 * (k % 2))
            pygame.draw.circle(s, (42, 140, 42), p, br)
            pygame.draw.circle(s, (150, 248, 130), (p[0] - br * 0.18, p[1] - br * 0.18), br * 0.65)
        pygame.draw.arc(s, (34, 112, 34), (cx - r * 0.7, cy - r * 0.7, r * 1.4, r * 1.4), th, th + 1.4, max(3, int(r * 0.10)))
    elif key == "frosty":  # ice ball: crisp 6-arm snowflake
        for k in range(6):
            a = th + k * math.pi / 3
            _round_line(s, WHITE, (cx, cy), _rot(cx, cy, r * 0.82, a), max(3, int(r * 0.09)))
            _round_line(s, WHITE, _rot(cx, cy, r * 0.5, a), _rot(cx, cy, r * 0.68, a + 0.35), max(2, int(r * 0.06)))
            _round_line(s, WHITE, _rot(cx, cy, r * 0.5, a), _rot(cx, cy, r * 0.68, a - 0.35), max(2, int(r * 0.06)))
    elif key == "blaze":  # fire ball: dual-tone flame tongues
        for k in range(5):
            a = th + k * 2 * math.pi / 5
            pts = [_rot(cx, cy, r * 0.25, a - 0.35), _rot(cx, cy, r * 1.05, a), _rot(cx, cy, r * 0.25, a + 0.35)]
            pygame.draw.polygon(s, (255, 206, 20), pts)
            pts_in = [_rot(cx, cy, r * 0.25, a - 0.18), _rot(cx, cy, r * 0.78, a), _rot(cx, cy, r * 0.25, a + 0.18)]
            pygame.draw.polygon(s, (255, 248, 165), pts_in)
    elif key == "shadow":  # ninja ball: violet mask band with trim
        a, b = _rot(cx, cy, r * 1.05, th - 0.25), _rot(cx, cy, r * 1.05, th + math.pi + 0.25)
        pygame.draw.line(s, (142, 42, 224), a, b, max(6, int(r * 0.42)))
        pygame.draw.line(s, (196, 112, 255), a, b, max(2, int(r * 0.12)))
    elif key == "comet":  # meteor rock: beveled impact craters
        for k, d in enumerate((0.45, 0.60, 0.32)):
            p = _rot(cx, cy, r * d, th + k * 2.1)
            cr = r * (0.16 - 0.03 * k)
            pygame.draw.circle(s, (168, 136, 118), (p[0] + cr * 0.15, p[1] + cr * 0.15), cr * 1.05)
            pygame.draw.circle(s, (86, 62, 50), p, cr)
    elif key in ("dummy", "dummy_gold"):  # 4-quadrant crash-test shell
        q_col = (34, 34, 46) if key == "dummy_gold" else (255, 205, 20)
        for k in (0, 2):
            a0 = th + k * math.pi / 2
            pts = [(cx, cy)] + [_rot(cx, cy, r * 1.2, a0 + u * (math.pi / 2) / 6) for u in range(7)]
            pygame.draw.polygon(s, q_col, pts)
        if key == "dummy_gold":
            pygame.draw.circle(s, (255, 238, 128), (cx, cy), r * 0.42)
        lw = max(3, int(r * 0.09))
        for k in range(4):
            ang = th + k * math.pi / 2
            pygame.draw.line(s, BLACK, _rot(cx, cy, r * 0.56, ang), _rot(cx, cy, r * 1.02, ang), lw)


# ------------------------------------------------------------------------------------------------ face (at 2x)
STYLE_MOUTH = {"smug": "smirk", "nervous": "wobble", "grinning": "grin", "smirking": "smirk", "scowling": "frown",
               "focused": "flat", "visor": "flat", "chill": "smile", "furrowed": "frown", "dizzy": "zig", "dot": "dot"}


def _spiral(s: pygame.Surface, c: tuple[float, float], rr: float, t: float, col=BLACK) -> None:
    pts = [_rot(c[0], c[1], rr * u / 16, t * 9 + u * 0.85) for u in range(17)]
    _round_lines(s, col, pts, max(2, int(rr * 0.18)))


def _star(s: pygame.Surface, c: tuple[float, float], rr: float, col=(255, 210, 0), outline: bool = True) -> None:
    pts = [_rot(c[0], c[1], rr if i % 2 == 0 else rr * 0.44, -math.pi / 2 + i * math.pi / 5) for i in range(10)]
    pygame.draw.polygon(s, col, pts)
    if outline:
        pts_in = [_rot(c[0], c[1], rr * 0.56 if i % 2 == 0 else rr * 0.25, -math.pi / 2 + i * math.pi / 5) for i in range(10)]
        pygame.draw.polygon(s, (255, 250, 175), pts_in)
        pygame.draw.polygon(s, BLACK, pts, max(2, int(rr * 0.14)))


def _draw_sweat_drop(s: pygame.Surface, tip: tuple[float, float], size: float, fa: float) -> None:
    """Glossy cartoon teardrop sweat bead rotated with face angle fa."""
    ca, sa = math.cos(fa), math.sin(fa)

    def Q(x: float, y: float) -> tuple[float, float]:
        return tip[0] + x * ca - y * sa, tip[1] + x * sa + y * ca

    bulge = Q(0, size * 0.65)
    pts = [Q(0, -size * 0.55), Q(size * 0.42, size * 0.45), Q(0, size * 0.95), Q(-size * 0.42, size * 0.45)]
    pygame.draw.polygon(s, BLACK, pts)
    pygame.draw.circle(s, BLACK, bulge, size * 0.44 + max(1.5, size * 0.14))
    pygame.draw.polygon(s, (88, 206, 255), pts)
    pygame.draw.circle(s, (88, 206, 255), bulge, size * 0.42)
    pygame.draw.circle(s, WHITE, Q(-size * 0.14, size * 0.48), max(1.5, size * 0.15))


def _draw_clipped_lid(s: pygame.Surface, c: tuple[float, float], er: float, fa: float,
                      lid_col: tuple[int, int, int], cover: float = 0.44) -> None:
    """Smooth clipped half-eyelid (replaces boxy pygame.draw.rect)."""
    d = max(8, int(er * 2.6))
    es = pygame.Surface((d, d), pygame.SRCALPHA)
    ec = d / 2
    ca, sa = math.cos(fa), math.sin(fa)
    # Build upper half-plane polygon in local rotated eye frame
    y_cut = -er + er * 2.0 * cover
    poly = [
        (ec + (-er * 1.4) * ca - (-er * 1.4) * sa, ec + (-er * 1.4) * sa + (-er * 1.4) * ca),
        (ec + (er * 1.4) * ca - (-er * 1.4) * sa, ec + (er * 1.4) * sa + (-er * 1.4) * ca),
        (ec + (er * 1.4) * ca - y_cut * sa, ec + (er * 1.4) * sa + y_cut * ca),
        (ec + (-er * 1.4) * ca - y_cut * sa, ec + (-er * 1.4) * sa + y_cut * ca),
    ]
    pygame.draw.polygon(es, (*lid_col, 255), poly)
    # Crisp dark lash edge along bottom of eyelid
    _round_line(es, BLACK, poly[3], poly[2], max(2, int(er * 0.22)))
    # Clip strictly to the eye disc
    em = pygame.Surface((d, d), pygame.SRCALPHA)
    pygame.draw.circle(em, (255, 255, 255, 255), (ec, ec), er)
    es.blit(em, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    s.blit(es, es.get_rect(center=(int(c[0]), int(c[1]))))


def draw_face(s: pygame.Surface, cx: float, cy: float, r: float, fa: float, expression: str, style: str,
              look=(0.0, 0.0), t: float = 0.0, force_grin: bool = False, dummy: bool = False,
              falling: bool = False, key: str = "", base_col: tuple[int, int, int] = (255, 122, 0),
              phase: str = "", infected: bool = False) -> None:
    """Expressive face rotated by fa (radians). Crisp at 2x supersampling and readable at every size."""
    ca, sa = math.cos(fa), math.sin(fa)

    def P(x: float, y: float) -> tuple[float, float]:
        return cx + x * ca - y * sa, cy + x * sa + y * ca

    ex, ey, er = r * 0.34, -r * 0.12, r * 0.245
    lw = max(2, int(r * 0.09))
    eye_outline = max(2, int(r * 0.065))

    if dummy:
        # Crash Dummy goofy faces: FALLING (O_O scream) | HIT (X_X + tongue) | NORMAL (googly + tiny "o")
        my = r * 0.34
        if falling or expression == "scared":
            for sx in (-1, 1):
                c = P(sx * r * 0.36, -r * 0.14)
                rr = er * 1.36
                pygame.draw.circle(s, BLACK, c, rr + eye_outline)
                pygame.draw.circle(s, WHITE, c, rr)
                pygame.draw.circle(s, BLACK, c, max(2, int(rr * 0.24)))
                pygame.draw.circle(s, WHITE, (c[0] - rr * 0.12, c[1] - rr * 0.12), max(1, int(rr * 0.10)))
            mc = P(0, my + r * 0.04)
            scream = pygame.Rect(mc[0] - r * 0.22, mc[1] - r * 0.26, r * 0.44, r * 0.52)
            pygame.draw.ellipse(s, BLACK, scream.inflate(eye_outline * 2, eye_outline * 2))
            pygame.draw.ellipse(s, (95, 16, 32), scream)
            pygame.draw.ellipse(s, (245, 92, 115), (mc[0] - r * 0.13, mc[1] + r * 0.04, r * 0.26, r * 0.18))
        elif expression in ("dizzy", "eliminated"):
            for sx in (-1, 1):
                c = P(sx * ex, ey)
                rr = er * 1.08
                pygame.draw.circle(s, WHITE, c, rr)
                pygame.draw.circle(s, BLACK, c, rr, eye_outline)
                k = rr * 0.58
                _round_line(s, BLACK, (c[0] - k, c[1] - k), (c[0] + k, c[1] + k), lw)
                _round_line(s, BLACK, (c[0] - k, c[1] + k), (c[0] + k, c[1] - k), lw)
            _round_line(s, BLACK, P(-r * 0.28, my), P(r * 0.28, my), lw)
            tc = P(r * 0.08, my + r * 0.16)
            pygame.draw.circle(s, BLACK, tc, r * 0.15 + eye_outline)
            pygame.draw.circle(s, (250, 90, 118), tc, r * 0.15)
            _round_line(s, BLACK, P(r * 0.08, my + r * 0.03), P(r * 0.08, my + r * 0.22), max(2, lw - 2))
        else:
            for idx, sx in enumerate((-1, 1)):
                c = P(sx * r * 0.35, ey)
                rr = er * (1.22 if idx == 0 else 1.06)
                pygame.draw.circle(s, BLACK, c, rr + eye_outline)
                pygame.draw.circle(s, WHITE, c, rr)
                wob = math.sin(t * 4.5 + idx * 2.3) * rr * 0.14
                px = c[0] + sx * rr * 0.32 + wob
                py = c[1] + (-rr * 0.18 if idx == 0 else rr * 0.22)
                pr = max(2, int(rr * 0.40))
                pygame.draw.circle(s, BLACK, (px, py), pr)
                pygame.draw.circle(s, WHITE, (px - pr * 0.30, py - pr * 0.30), max(1, int(pr * 0.34)))
            mc = P(0, my + r * 0.02)
            pygame.draw.circle(s, BLACK, mc, max(3, int(r * 0.13)) + eye_outline)
            pygame.draw.circle(s, (80, 20, 30), mc, max(2, int(r * 0.11)))
        return

    # Zombie infection glowing bio-eyes & snarling zigzag grin!
    if infected and not dummy:
        for sx in (-1, 1):
            c = P(sx * ex, ey)
            pygame.draw.circle(s, (18, 48, 16), c, er * 1.18 + eye_outline)
            pygame.draw.circle(s, (186, 255, 42), c, er * 1.12)
            pr = er * 0.42
            px = c[0] + look[0] * er * 0.32
            py = c[1] + look[1] * er * 0.32
            pygame.draw.circle(s, (22, 46, 12), (px, py), pr)
            pygame.draw.circle(s, (245, 255, 195), (px - pr * 0.30, py - pr * 0.30), max(1.5, pr * 0.34))
            _round_line(s, (18, 44, 14), P(sx * (ex + er), ey - er * 1.35), P(sx * (ex - er * 0.6), ey - er * 0.8), lw)
        my = r * 0.38
        zig = [P(-r * 0.30 + i * r * 0.15, my + (r * 0.08 if i % 2 else -r * 0.06)) for i in range(5)]
        _round_lines(s, (18, 44, 14), zig, lw + 1)
        return

    # Special CRT glowing face for Glitch (dark body needs luminous neon eyes & mouth!)
    if key == "glitch":
        neon = GLITCH_CRIMSON if phase == "LEAD" else GLITCH_CYAN
        bright = _mix(neon, WHITE, 0.55)
        for sx in (-1, 1):
            c = P(sx * ex, ey)
            if expression == "eliminated":
                k = er * 0.82
                _round_line(s, neon, (c[0] - k, c[1] - k), (c[0] + k, c[1] + k), lw + 1)
                _round_line(s, neon, (c[0] - k, c[1] + k), (c[0] + k, c[1] - k), lw + 1)
            elif expression == "celebrating" or force_grin:
                _star(s, c, er * 1.25, col=(255, 224, 48), outline=True)
            elif expression == "dizzy":
                pygame.draw.circle(s, (*neon, 65), c, er * 1.35)
                pygame.draw.circle(s, (18, 22, 32), c, er * 1.05)
                _spiral(s, c, er * 0.95, t + sx, col=bright)
            else:
                # Glowing CRT visor-pixel eyes with hot white core
                pygame.draw.circle(s, (*neon, 95), c, er * 1.32)
                pygame.draw.circle(s, neon, c, er * 0.92)
                lx = c[0] + look[0] * er * 0.30
                ly = c[1] + look[1] * er * 0.30
                pygame.draw.circle(s, WHITE, (lx, ly), er * 0.50)
                if expression == "angry":
                    _round_line(s, neon, P(sx * (ex + er), ey - er * 1.35), P(sx * (ex - er * 0.6), ey - er * 0.8), lw)
        my = r * 0.38
        zig = [P(-r * 0.28 + i * r * 0.14, my + (r * 0.07 if i % 2 else -r * 0.07)) for i in range(5)]
        _round_lines(s, (*neon, 120), zig, lw + max(3, int(r * 0.08)))
        _round_lines(s, bright, zig, lw)
        return

    # Subtle rosy blush cheeks for expressive warmth
    blush = (expression in ("happy", "celebrating") or force_grin
             or (expression == "neutral" and style in ("grinning", "chill", "nervous")))
    if blush and expression not in ("eliminated", "angry"):
        for sx in (-1, 1):
            bc = P(sx * r * 0.54, r * 0.16)
            brx, bry = max(3, int(r * 0.16)), max(2, int(r * 0.10))
            bs = pygame.Surface((brx * 2 + 2, bry * 2 + 2), pygame.SRCALPHA)
            pygame.draw.ellipse(bs, (255, 96, 136, 95), (1, 1, brx * 2, bry * 2))
            s.blit(bs, bs.get_rect(center=(int(bc[0]), int(bc[1]))))

    # Occasional natural blink during live play (never blinks when t == 0 on static portraits)
    blinking = False
    if t > 0.05 and expression in ("neutral", "happy") and not force_grin and style != "visor":
        phase_off = (sum(ord(ch) for ch in key) % 17) * 0.23
        if ((t + phase_off) % 3.9) < 0.10:
            blinking = True

    if style == "visor" and expression in ("neutral", "angry", "happy"):
        # Magneto's sleek armored glowing cyan visor with specular glass streak
        a, b = P(-r * 0.64, ey), P(r * 0.64, ey)
        vh = max(6, int(r * 0.44))
        _round_line(s, BLACK, a, b, vh + max(6, int(r * 0.16)))
        _round_line(s, (18, 92, 118), a, b, vh + 2)
        _round_line(s, (72, 248, 242), a, b, max(4, int(vh * 0.78)))
        # Bright upper glass reflection bar inside visor
        sa0, sb0 = P(-r * 0.52, ey - r * 0.08), P(r * 0.18, ey - r * 0.08)
        _round_line(s, (225, 255, 255), sa0, sb0, max(2, int(vh * 0.24)))
        if expression == "angry":
            for sx in (-1, 1):
                _round_line(s, BLACK, P(sx * r * 0.62, ey - r * 0.34), P(sx * r * 0.16, ey - r * 0.16), lw + 1)
    else:
        lid_col = shade(base_col, 0.84) if key != "floater" else (218, 224, 234)
        for sx in (-1, 1):
            c = P(sx * ex, ey)
            if expression == "eliminated":
                k = er * 0.78
                _round_line(s, BLACK, (c[0] - k, c[1] - k), (c[0] + k, c[1] + k), lw + 1)
                _round_line(s, BLACK, (c[0] - k, c[1] + k), (c[0] + k, c[1] - k), lw + 1)
            elif expression == "dizzy":
                pygame.draw.circle(s, BLACK, c, er + eye_outline)
                pygame.draw.circle(s, WHITE, c, er)
                _spiral(s, c, er * 0.92, t + sx)
            elif expression == "celebrating" or force_grin:
                _star(s, c, er * 1.24)
            elif expression == "happy" or blinking:
                # Crisp cheerful curved arc with rounded caps
                pts = [P(sx * ex + math.cos(a) * er * 0.95, ey - math.sin(a) * er * 0.72 + er * 0.22)
                       for a in (math.pi * u / 8 for u in range(9))]
                _round_lines(s, BLACK, pts, lw)
            else:
                big = 1.24 if expression == "scared" else 1.0
                rr = er * big
                # Subtle upper sclera depth tint + soft face shadow under eye
                pygame.draw.circle(s, (0, 0, 0, 42), (c[0], c[1] + max(2.0, r * 0.045)), rr + eye_outline)
                pygame.draw.circle(s, BLACK, c, rr + eye_outline)
                pygame.draw.circle(s, WHITE, c, rr)
                top_sh = P(sx * ex, ey - rr * 0.12)
                pygame.draw.circle(s, (222, 232, 248), top_sh, rr * 0.92)
                pygame.draw.circle(s, WHITE, P(sx * ex, ey + rr * 0.08), rr * 0.86)
                # Colored iris + deep pupil + glossy catchlight + lower iris bounce crescent (Pixar/Kirby life!)
                pr = rr * (0.36 if expression == "scared" else 0.56)
                px = c[0] + look[0] * rr * 0.34
                py = c[1] + look[1] * rr * 0.34
                iris_col = HERO_IRIS.get(key, (36, 52, 88))
                pygame.draw.circle(s, iris_col, (px, py), pr)
                pygame.draw.circle(s, (12, 14, 24), (px, py), pr * 0.72)
                # Warm luminous lower-right iris bounce crescent
                pygame.draw.circle(s, _mix(iris_col, WHITE, 0.55), (px + pr * 0.24, py + pr * 0.28), max(1.2, pr * 0.24))
                # Crisp glossy white upper-left catchlight
                pygame.draw.circle(s, WHITE, (px - pr * 0.32, py - pr * 0.32), max(1.8, pr * 0.36))
                # Clipped curved eyelids for smug / chill personalities
                if style == "smug" and expression == "neutral":
                    _draw_clipped_lid(s, c, rr, fa, lid_col, cover=0.45)
                elif style == "chill" and expression == "neutral":
                    _draw_clipped_lid(s, c, rr, fa, lid_col, cover=0.34)
                pygame.draw.circle(s, BLACK, c, rr + eye_outline * 0.35, eye_outline)

            if expression == "angry" or (style in ("scowling", "furrowed") and expression == "neutral"):
                a = P(sx * (ex + er * 1.05), ey - er * 1.48)
                b = P(sx * (ex - er * 0.65), ey - er * 0.86)
                _round_line(s, BLACK, a, b, lw + max(1, int(r * 0.03)))

    # Dizzy orbiting micro-stars
    if expression == "dizzy":
        for k in range(2):
            ang_s = t * 6.5 + k * math.pi
            sp_pt = P(math.cos(ang_s) * r * 0.56, -r * 0.66 + math.sin(ang_s) * r * 0.14)
            _star(s, sp_pt, r * 0.14, col=(255, 228, 48), outline=True)

    # Comic anger pulse mark for Grumble / intense anger
    if expression == "angry" and key in ("grumble", "juggernaut"):
        vc = P(r * 0.56, -r * 0.56)
        vs = r * 0.11
        for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            p0 = (vc[0] + dx * vs * 0.35, vc[1] + dy * vs * 0.95)
            pm = (vc[0] + dx * vs * 0.35, vc[1] + dy * vs * 0.35)
            p1 = (vc[0] + dx * vs * 0.95, vc[1] + dy * vs * 0.35)
            _round_lines(s, (255, 58, 72), [p0, pm, p1], max(2, int(r * 0.045)))

    # Mouth
    my = r * 0.38
    mouth = "grin" if force_grin or expression in ("celebrating", "happy") else STYLE_MOUTH.get(style, "smile")
    if expression == "scared":
        mouth = "o"
    if expression == "eliminated":
        mouth = "tongue"
    if expression == "angry":
        mouth = "frown"

    if mouth == "grin":
        pts = [P(-r * 0.36, my - r * 0.08), P(r * 0.36, my - r * 0.08), P(r * 0.18, my + r * 0.22),
               P(0, my + r * 0.28), P(-r * 0.18, my + r * 0.22)]
        pygame.draw.polygon(s, (124, 18, 42), pts)
        # Pink tongue + crisp white teeth strip
        pygame.draw.ellipse(s, (245, 92, 122),
                            pygame.Rect(P(0, my + r * 0.14)[0] - r * 0.14, P(0, my + r * 0.14)[1] - r * 0.08,
                                        r * 0.28, r * 0.16))
        teeth = [P(-r * 0.32, my - r * 0.07), P(r * 0.32, my - r * 0.07), P(r * 0.24, my + r * 0.04), P(-r * 0.24, my + r * 0.04)]
        pygame.draw.polygon(s, WHITE, teeth)
        pygame.draw.polygon(s, BLACK, pts, max(2, int(r * 0.065)))
    elif mouth == "o":
        mc = P(0, my + r * 0.02)
        pygame.draw.circle(s, BLACK, mc, r * 0.155 + eye_outline * 0.5)
        pygame.draw.circle(s, (105, 20, 38), mc, r * 0.13)
        pygame.draw.circle(s, (238, 86, 114), P(0, my + r * 0.07), r * 0.065)
    elif mouth == "tongue":
        _round_line(s, BLACK, P(-r * 0.26, my), P(r * 0.26, my), lw)
        tc = P(r * 0.08, my + r * 0.12)
        pygame.draw.circle(s, BLACK, tc, r * 0.12 + eye_outline * 0.6)
        pygame.draw.circle(s, (248, 88, 116), tc, r * 0.115)
        _round_line(s, BLACK, P(r * 0.08, my + r * 0.02), P(r * 0.08, my + r * 0.16), max(2, lw // 2))
    elif mouth == "frown":
        _round_lines(s, BLACK, [P(-r * 0.25, my + r * 0.10), P(0, my - r * 0.03), P(r * 0.25, my + r * 0.10)], lw)
    elif mouth == "smirk":
        _round_lines(s, BLACK, [P(-r * 0.22, my + r * 0.01), P(r * 0.08, my + r * 0.05), P(r * 0.27, my - r * 0.09)], lw)
    elif mouth == "wobble":
        _round_lines(s, BLACK, [P(-r * 0.24 + i * r * 0.12, my + (r * 0.05 if i % 2 else -r * 0.03)) for i in range(5)], lw)
    elif mouth == "zig":
        _round_lines(s, BLACK, [P(-r * 0.24 + i * r * 0.12, my + (r * 0.06 if i % 2 else -r * 0.06)) for i in range(5)], lw)
    elif mouth == "flat":
        _round_line(s, BLACK, P(-r * 0.21, my), P(r * 0.21, my), lw)
    else:
        _round_lines(s, BLACK, [P(-r * 0.25, my - r * 0.04), P(0, my + r * 0.10), P(r * 0.25, my - r * 0.04)], lw)

    # Glossy comic sweat drop when scared or nervous
    if (style == "nervous" or expression == "scared") and expression not in ("eliminated", "celebrating"):
        drop_y = -r * 0.56 + ((t * 36) % (r * 0.26))
        _draw_sweat_drop(s, P(r * 0.68, drop_y), r * 0.17, fa)


# ------------------------------------------------------------------------------------------------ limbs (event-only)
def _limb(s: pygame.Surface, a: tuple[float, float], b: tuple[float, float], w: int) -> None:
    _round_line(s, BLACK, a, b, w)
    pygame.draw.circle(s, BLACK, b, w * 0.82)
    pygame.draw.circle(s, WHITE, b, w * 0.48)


def draw_limbs(s: pygame.Surface, cx: float, cy: float, r: float, fa: float, pose: str, vel, angvel: float,
               t: float, zoom: float, hit_dir=None) -> None:
    """ZERO legs anywhere. Retractable event-only cartoon arms: flail (falling), splat (heavy hit), victory (card)."""
    if pose not in ("flail", "splat", "victory"):
        return
    w = max(2, int(5 * zoom))
    vx, vy = vel
    sp = math.hypot(vx, vy)
    L = r * 0.80
    sh = [(-r * 0.94, 0.02 * r), (r * 0.94, 0.02 * r)]
    ca, sa = math.cos(fa), math.sin(fa)

    def P(x: float, y: float) -> tuple[float, float]:
        return cx + x * ca - y * sa, cy + x * sa + y * ca

    if pose == "flail":
        f = 14 + abs(vy) / 60 + abs(angvel) * 0.8
        for k, (x, y) in enumerate(sh):
            base = P(x, y)
            side = -1 if k == 0 else 1
            wave = math.sin(t * f + k * 2.1) * 0.45
            ang = fa - math.pi / 2 + side * 0.55 + wave
            _limb(s, base, _rot(base[0], base[1], L * 1.15, ang), w)
    elif pose == "splat":
        hd = hit_dir if hit_dir is not None else (math.atan2(vy, vx) if sp > 1 else 0.0)
        for k in (0, 1):
            ang = hd + math.pi / 2 + (math.pi if k else 0.0)
            base = _rot(cx, cy, r * 0.85, ang)
            _limb(s, base, _rot(base[0], base[1], L * 1.05, ang), w)
    elif pose == "victory":
        hop = abs(math.sin(t * 7)) * r * 0.20
        for k, (x, y) in enumerate(sh):
            base = P(x, y - hop)
            wave = math.sin(t * 12 + k * 1.5) * 0.45
            ang = fa - math.pi / 2 + (-0.6 if k == 0 else 0.6) + wave
            _limb(s, base, _rot(base[0], base[1], L * 1.2, ang), w)


# ------------------------------------------------------------------------------------------------ the ball (2x SS)
def pose_for(falling: bool, vy: float, over_drop: bool, heavy_impact: bool, winner_card: bool) -> str:
    """Strict event-only arm states: none during normal rolling/sliding/bouncing."""
    if winner_card:
        return "victory"
    if falling or (over_drop and vy > 420):
        return "flail"
    if heavy_impact:
        return "splat"
    return "none"


def _blit_clipped(dst: pygame.Surface, layer: pygame.Surface, mask: pygame.Surface,
                  center: tuple[float, float], target_size: tuple[int, int] | None = None) -> None:
    if target_size is not None and layer.get_size() != target_size:
        layer = pygame.transform.smoothscale(layer, target_size)
    tmp = pygame.Surface(dst.get_size(), pygame.SRCALPHA)
    tmp.blit(layer, layer.get_rect(center=(int(center[0]), int(center[1]))))
    tmp.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    dst.blit(tmp, (0, 0))


def draw_ball(frame: pygame.Surface, hero: Hero | None, extra: Extra | None, pos, angle_deg: float, face_deg: float,
              vel, angvel: float, expression: str, pose: str, t: float, zoom: float, squash: float = 0.0,
              scale: float = 1.0, alpha: int = 255, force_grin: bool = False, phase: str = "", look=(0.0, 0.0),
              tint: tuple[int, int, int] | None = None, hit_flash: float = 0.0,
              infected: bool = False, power_glow: float = 0.0) -> None:
    is_gold_dummy = bool(hero is None and extra is not None and getattr(extra, "golden", False))
    if hero is not None:
        from src.characters.personality import ALWAYS_GRUMPY, expression_for
        expression = expression_for(hero.key, expression)
        if hero.key in ALWAYS_GRUMPY:
            force_grin = False
    key = hero.key if hero else ("dummy_gold" if is_gold_dummy else "dummy")
    shape = hero.shape if hero else "circle"
    if hero:
        w0, h0 = hero.size
    else:
        w0 = h0 = extra.radius if extra else 20
    k = zoom * scale
    w, h = w0 * k, h0 * k
    r = max(w, h)
    rr = r if shape != "square" else w * 1.15
    out_size = max(12, int(rr * 2 + 32))
    size = out_size * SS
    s = pygame.Surface((size, size), pygame.SRCALPHA)
    cx = cy = size / 2
    w2, h2, r2 = w * SS, h * SS, r * SS
    th = math.radians(angle_deg)
    fa = math.radians(face_deg)

    if tint is not None:
        # Smooth 2x-supersampled chromatic silhouette ghost (Dash ice trails & Glitch RGB split)
        _silhouette(s, cx, cy, shape, w2, h2, th, (*tint, alpha))
        out = pygame.transform.smoothscale(s, (out_size, out_size))
        frame.blit(out, out.get_rect(center=(int(pos[0]), int(pos[1]))))
        return

    base = rgb(hero.colour) if hero else ((255, 212, 48) if is_gold_dummy else (216, 220, 226))
    if infected:
        base = _mix(base, (72, 232, 64), 0.72)
    material = MATERIAL_BY_KEY.get(key, "glossy")
    neon = GLITCH_CRIMSON if phase == "LEAD" else GLITCH_CYAN
    ink = _ink_color(base, key)
    if infected:
        ink = (18, 58, 16)
        pulse_r = w2 * (1.22 + 0.07 * math.sin(t * 10.0))
        pygame.draw.circle(s, (72, 255, 64, 72), (cx, cy), pulse_r)
        pygame.draw.circle(s, (152, 255, 64, 175), (cx, cy), w2 * 1.14, max(3, int(3.0 * zoom * SS)))
    if power_glow > 0.02:
        pg_col = neon if key == "glitch" else _mix(base, WHITE, 0.45)
        pg_r = w2 * (1.12 + 0.34 * (1.0 - power_glow))
        pygame.draw.circle(s, (*pg_col, int(195 * power_glow)), (cx, cy), pg_r, max(3, int(4.5 * zoom * SS)))
    if hero and hero.key == "glitch" and not infected:
        base = (16, 17, 24)
        # Soft layered plasma halo around Glitch
        pygame.draw.circle(s, (*neon, 48), (cx, cy), w2 * 1.32)
        pygame.draw.circle(s, (*neon, 95), (cx, cy), w2 * 1.18)

    # 1) Deep saturated colored ink outline + iconic silhouette accents (Grumble velcro tufts) + base fill
    out_w = OUTLINE * max(0.68, min(1.35, zoom)) * SS
    if key == "grumble":
        for k_t in range(12):
            ta = th + k_t * math.pi / 6
            tp = _rot(cx, cy, w2 * 0.96, ta)
            pygame.draw.circle(s, ink, tp, w2 * 0.16 + out_w * 0.55)
    _silhouette(s, cx, cy, shape, w2, h2, th, ink, grow=out_w)
    if key == "grumble":
        for k_t in range(12):
            ta = th + k_t * math.pi / 6
            tp = _rot(cx, cy, w2 * 0.96, ta)
            pygame.draw.circle(s, shade(base, 0.88), tp, w2 * 0.14)
    _silhouette(s, cx, cy, shape, w2, h2, th, base)

    # Exact silhouette clipping mask at 2x
    mask = pygame.Surface((size, size), pygame.SRCALPHA)
    _silhouette(mask, cx, cy, shape, max(1.0, w2 - 1.0), max(1.0, h2 - 1.0), th, (255, 255, 255, 255))

    # 2) Rotating surface art clipped to silhouette
    pat = pygame.Surface((size, size), pygame.SRCALPHA)
    _pattern(pat, key, cx, cy, min(w2, h2) if shape == "oval" else w2, th, t, phase)
    pat.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    s.blit(pat, (0, 0))

    # 3) Cached 3D spherical shading (studio softbox reflection + hue-shifted shadow + rim bounce + material finish)
    shade_base = neon if (key == "glitch" and not infected) else base
    rad_bucket = max(12, int(round(r2 / 4.0)) * 4)
    sh_layer, sp_layer = _shade_layers(rad_bucket, "jelly" if infected else material, shade_base)
    shade_target = (max(8, int(w2 * 2.08)), max(8, int(h2 * 2.08))) if shape == "oval" else (max(8, int(r2 * 2.10)), max(8, int(r2 * 2.10)))
    _blit_clipped(s, sh_layer, mask, (cx, cy), shade_target)
    _blit_clipped(s, sp_layer, mask, (cx, cy), shade_target)

    # Glitch jagged neon plasma ring over the shaded orb
    if hero and hero.key == "glitch" and not infected:
        pts = [_rot(cx, cy, w2 * (1.00 if i % 2 else 1.18), th + i * math.pi / 9) for i in range(18)]
        pygame.draw.polygon(s, neon, pts, max(3, int(3.4 * zoom * SS)))

    # 4) Expressive 2x face (colored irises, glossy catchlights, subtle blink, zombie mode)
    draw_face(
        s, cx, cy, min(w2, h2) * (1.0 if shape != "oval" else 1.15), fa, expression,
        hero.face if hero else "dot", look, t, force_grin,
        dummy=(hero is None), falling=(pose == "flail"),
        key=key, base_col=base, phase=phase, infected=infected,
    )

    # 5) Crisp impact hit-flash (Smash-style 2-3 frame white flash on heavy collision)
    if hit_flash > 0.02:
        fl = pygame.Surface((size, size), pygame.SRCALPHA)
        _silhouette(fl, cx, cy, shape, w2, h2, th, (255, 255, 255, int(min(200, 185 * hit_flash))))
        s.blit(fl, (0, 0))
        _silhouette(s, cx, cy, shape, w2, h2, th, (255, 255, 255, int(min(240, 220 * hit_flash))),
                    grow=out_w * 0.75, width=max(2, int(3.0 * zoom * SS)))

    # 6) Squash & stretch + single clean 2x -> 1x downsample (eliminates 1x double-rotation blur)
    vx, vy = vel
    sp = math.hypot(vx, vy)
    if key == "dash":
        along, across = 1.0 + 0.04 * squash, 1.0 - 0.03 * squash
    elif key == "boing":
        along = 1.0 + 0.30 * squash if squash > 0 else 1.0 + 0.18 * min(1.0, max(0.0, (sp - 240) / 480))
        across = 1.0 - 0.22 * squash if squash > 0 else 1.0 - 0.14 * min(1.0, max(0.0, (sp - 240) / 480))
    else:
        along = 1.0 + 0.20 * squash if squash > 0 else 1.0 + 0.11 * min(1.0, max(0.0, (sp - 300) / 600))
        across = 1.0 - 0.16 * squash if squash > 0 else 1.0 - 0.09 * min(1.0, max(0.0, (sp - 300) / 600))

    if abs(along - 1.0) > 0.02 and key != "dash":
        sx_f = across if squash > 0 else along
        sy_f = along if squash > 0 else across
        if sp <= 1.0:
            out = pygame.transform.smoothscale(s, (max(1, int(out_size * sx_f)), max(1, int(out_size * sy_f))))
        else:
            vdeg = math.degrees(math.atan2(vy, vx))
            rot = pygame.transform.rotate(s, vdeg)
            rot = pygame.transform.smoothscale(rot, (max(1, int(rot.get_width() * sx_f)),
                                                     max(1, int(rot.get_height() * sy_f))))
            rot = pygame.transform.rotate(rot, -vdeg)
            out = pygame.transform.smoothscale(rot, (max(1, rot.get_width() // SS), max(1, rot.get_height() // SS)))
    else:
        out = pygame.transform.smoothscale(s, (out_size, out_size))

    if alpha < 255:
        out.set_alpha(alpha)

    # Event-only arms behind the body
    if pose != "none":
        draw_limbs(frame, pos[0], pos[1], rr * 0.96, fa, pose, vel, angvel, t, zoom * scale)
    frame.blit(out, out.get_rect(center=(int(pos[0]), int(pos[1]))))


def body_radius(hero: Hero | None, extra: Extra | None) -> float:
    if hero:
        return hero.radius
    return extra.radius if extra else 20
