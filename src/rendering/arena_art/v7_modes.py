"""Custom cartoon renderers for the 4 v7 signature match arenas:
  king_of_the_ring, rotating_cage, zombie_outbreak, crown_colosseum.
"""
from __future__ import annotations

import math

import pygame

from src.characters.roster import HERO_BY_KEY
from src.rendering import balls, hud
from src.rendering.arena_art import over, prop, static, under

BLACK = (16, 18, 28)
WHITE = (255, 255, 255)


def _w(cam, v: float, lo: int = 2) -> int:
    return max(lo, int(v * cam.zoom))


@static("v7_hidden")
def _v7_hidden(r, cam, s, zone, t_anim, play_t):
    """Geometry already drawn with custom styling inside @under."""
    return


# ================================================================================================ 1. KING OF THE RING
@under("king_of_the_ring")
def _kotr_under(r, cam, fi, zone, t_anim, play_t):
    cx, cy = cam.to_screen(0.0, 0.0)
    ring_r = float(zone.get("kotr_r", 278.0))
    rr = ring_r * cam.zoom

    # Dramatic arena spotlight glow behind the octagon
    glow = pygame.Surface((int(rr * 2.6 + 60), int(rr * 2.6 + 60)), pygame.SRCALPHA)
    gc = glow.get_width() / 2
    pygame.draw.circle(glow, (255, 196, 48, 30), (gc, gc), rr * 1.24)
    pygame.draw.circle(glow, (255, 72, 92, 42), (gc, gc), rr * 1.10)
    r.frame.blit(glow, glow.get_rect(center=(int(cx), int(cy))))

    # Outer danger threshold ring (original max radius)
    max_rr = 278.0 * cam.zoom
    pygame.draw.circle(r.frame, (255, 64, 88), (int(cx), int(cy)), int(max_rr), max(2, _w(cam, 3)))

    # Shrinking gladiator octagon platform
    pts = [(cx + math.cos(math.pi / 8 + i * math.pi / 4) * rr,
            cy + math.sin(math.pi / 8 + i * math.pi / 4) * rr) for i in range(8)]
    pts_out = [(cx + math.cos(math.pi / 8 + i * math.pi / 4) * (rr + _w(cam, 12)),
                cy + math.sin(math.pi / 8 + i * math.pi / 4) * (rr + _w(cam, 12))) for i in range(8)]
    pygame.draw.polygon(r.frame, BLACK, pts_out)
    pygame.draw.polygon(r.frame, (46, 52, 78), pts)
    # Inner boxing canvas + glowing danger border
    pts_in = [(cx + math.cos(math.pi / 8 + i * math.pi / 4) * (rr * 0.84),
               cy + math.sin(math.pi / 8 + i * math.pi / 4) * (rr * 0.84)) for i in range(8)]
    pygame.draw.polygon(r.frame, (62, 72, 108), pts_in)
    danger_col = (255, 72, 88) if ring_r < 210 else (255, 206, 48)
    pygame.draw.polygon(r.frame, danger_col, pts, _w(cam, 7))
    # Center ring circle + cross lines
    pygame.draw.circle(r.frame, (94, 108, 154), (int(cx), int(cy)), int(rr * 0.42), _w(cam, 4))
    pygame.draw.line(r.frame, (86, 98, 140), (cx - rr * 0.72, cy), (cx + rr * 0.72, cy), _w(cam, 3))
    pygame.draw.line(r.frame, (86, 98, 140), (cx, cy - rr * 0.72), (cx, cy + rr * 0.72), _w(cam, 3))

    # Shockwave pulse ring when bout shock triggers
    shock = float(zone.get("kotr_shock", 0.0))
    if shock > 0.02:
        sr = rr * (0.25 + 0.85 * (1.0 - shock))
        pygame.draw.circle(r.frame, (255, 224, 82), (int(cx), int(cy)), int(sr), max(3, _w(cam, 8 * shock)))


@prop("kotr_post")
def _kotr_post(r, cam, st, i, x, y, ang, fi):
    p = cam.to_screen(x, y)
    rr = 16.0 * cam.zoom
    pygame.draw.circle(r.frame, BLACK, p, rr + _w(cam, 4))
    pygame.draw.circle(r.frame, (255, 78, 92), p, rr)
    pygame.draw.circle(r.frame, (255, 224, 108), p, rr * 0.56)
    pygame.draw.circle(r.frame, WHITE, (p[0] - rr * 0.25, p[1] - rr * 0.25), max(2.0, rr * 0.22))


@over("king_of_the_ring")
def _kotr_over(r, cam, fi, zone, t_anim, play_t):
    champ = zone.get("kotr_champ")
    chal = zone.get("kotr_chal")
    bout = int(zone.get("kotr_bout", 1))
    total = int(zone.get("kotr_total", 9))
    streak = int(zone.get("kotr_streak", 0))
    if not champ:
        return
    # Crisp matchup card below the ring (clear of captions & header!)
    cx, cy = cam.to_screen(0.0, 340.0)
    cy = min(1360.0, max(1160.0, cy))
    c_name = HERO_BY_KEY[champ].name.upper() if champ in HERO_BY_KEY else str(champ).upper()
    if chal and chal in HERO_BY_KEY:
        ch_name = HERO_BY_KEY[chal].name.upper()
        title = f"BOUT {bout}/{total}  •  {c_name} VS {ch_name}"
    else:
        title = f"KING OF THE RING  •  {c_name}"
    t_surf = hud.fit_width(hud.outlined(title, 34, fill=(255, 226, 68), width=4), 880)
    box = t_surf.get_rect(center=(int(cx), int(cy))).inflate(44, 22)
    plate = pygame.Surface(box.size, pygame.SRCALPHA)
    pygame.draw.rect(plate, (16, 20, 40, 225), plate.get_rect(), border_radius=20)
    pygame.draw.rect(plate, (255, 206, 48, 250), plate.get_rect(), 4, border_radius=20)
    r.frame.blit(plate, box.topleft)
    r.frame.blit(t_surf, t_surf.get_rect(center=box.center))
    if streak >= 1:
        st_surf = hud.outlined(f"{c_name} STREAK: {streak}W!", 28, fill=(255, 118, 56), width=4)
        r.frame.blit(st_surf, st_surf.get_rect(midtop=(int(cx), box.bottom + 8)))


# ================================================================================================ 2. ROTATING CAGE
_RC_COLORS = (
    ((0, 232, 255), (170, 252, 255)),   # Inner: electric cyan
    ((255, 206, 36), (255, 246, 170)),  # Middle: radiant gold
    ((255, 68, 178), (255, 188, 232)),  # Outer: arcade magenta
)


@under("rotating_cage")
def _rc_under(r, cam, fi, zone, t_anim, play_t):
    # Sleek deep arcade sky backdrop inside fixed screen
    sx0, sy0 = cam.to_screen(0.0, -400.0)
    sx1, sy1 = cam.to_screen(1080.0, 1520.0)
    w_r, h_r = max(1, int(sx1 - sx0)), max(1, int(sy1 - sy0))
    top_c, bot_c = (14, 18, 42), (32, 22, 66)
    band = max(8, h_r // 36)
    for k in range(0, h_r, band):
        u = k / max(1, h_r)
        col = (int(top_c[0] + (bot_c[0] - top_c[0]) * u),
               int(top_c[1] + (bot_c[1] - top_c[1]) * u),
               int(top_c[2] + (bot_c[2] - top_c[2]) * u))
        pygame.draw.rect(r.frame, col, (sx0, sy0 + k, w_r, band + 1))

    cx, cy = cam.to_screen(float(zone.get("rc_cx", 540.0)), float(zone.get("rc_cy", 740.0)))
    esc_r = float(zone.get("rc_escape_r", 456.0)) * cam.zoom
    # Dashed glowing green ESCAPE ZONE perimeter ring
    n_dash = 36
    for k in range(n_dash):
        a0 = t_anim * 0.4 + k * 2 * math.pi / n_dash
        a1 = a0 + (2 * math.pi / n_dash) * 0.52
        p0 = (cx + math.cos(a0) * esc_r, cy + math.sin(a0) * esc_r)
        p1 = (cx + math.cos(a1) * esc_r, cy + math.sin(a1) * esc_r)
        pygame.draw.line(r.frame, (72, 255, 138), p0, p1, max(3, _w(cam, 5)))
    lbl = hud.outlined("ESCAPE ZONE", 28, fill=(96, 255, 156), width=4)
    r.frame.blit(lbl, lbl.get_rect(center=(int(cx), int(cy - esc_r - 24 * cam.zoom))))

    # Expanding crimson laser danger core in the center
    core_r = float(zone.get("rc_core_r", 0.0)) * cam.zoom
    if core_r > 4.0:
        pulse = 1.0 + 0.05 * math.sin(t_anim * 14.0)
        glow_d = int(core_r * 2.5 + 16)
        gs = pygame.Surface((glow_d, glow_d), pygame.SRCALPHA)
        gc = glow_d / 2
        pygame.draw.circle(gs, (255, 36, 68, 72), (gc, gc), core_r * 1.18 * pulse)
        pygame.draw.circle(gs, (255, 58, 78, 190), (gc, gc), core_r)
        pygame.draw.circle(gs, (255, 224, 118, 220), (gc, gc), core_r * 0.62)
        r.frame.blit(gs, gs.get_rect(center=(int(cx), int(cy))))
        pygame.draw.circle(r.frame, BLACK, (int(cx), int(cy)), int(core_r), max(3, _w(cam, 5)))


def _draw_rc_ring(r, cam, st, x, y, ang, col_idx: int):
    fill, hi = _RC_COLORS[col_idx % len(_RC_COLORS)]
    ca, sa = math.cos(ang), math.sin(ang)
    for sh in st["shapes"]:
        if sh["type"] == "seg":
            a = cam.to_screen(x + sh["a"][0] * ca - sh["a"][1] * sa, y + sh["a"][0] * sa + sh["a"][1] * ca)
            b = cam.to_screen(x + sh["b"][0] * ca - sh["b"][1] * sa, y + sh["b"][0] * sa + sh["b"][1] * ca)
            w = _w(cam, sh["r"] * 2.0, 5)
            pygame.draw.line(r.frame, BLACK, a, b, w + _w(cam, 8))
            pygame.draw.line(r.frame, fill, a, b, w)
            pygame.draw.line(r.frame, hi, a, b, max(2, w // 3))
            for p in (a, b):
                pygame.draw.circle(r.frame, BLACK, p, w / 2 + _w(cam, 4))
                pygame.draw.circle(r.frame, fill, p, w / 2)


@prop("rc_ring_0")
def _rc_ring_0(r, cam, st, i, x, y, ang, fi):
    _draw_rc_ring(r, cam, st, x, y, ang, 0)


@prop("rc_ring_1")
def _rc_ring_1(r, cam, st, i, x, y, ang, fi):
    _draw_rc_ring(r, cam, st, x, y, ang, 1)


@prop("rc_ring_2")
def _rc_ring_2(r, cam, st, i, x, y, ang, fi):
    _draw_rc_ring(r, cam, st, x, y, ang, 2)


@over("rotating_cage")
def _rc_over(r, cam, fi, zone, t_anim, play_t):
    # Animated glowing green chevrons pointing outward through each spinning ring's exit gap!
    cx, cy = cam.to_screen(float(zone.get("rc_cx", 540.0)), float(zone.get("rc_cy", 740.0)))
    bob = math.sin(t_anim * 10.0) * 6.0 * cam.zoom
    for rad, ang, gap, _col_i in zone.get("rc_rings") or ():
        d_px = (rad + 14.0) * cam.zoom + bob
        gx, gy = cx + math.cos(ang) * d_px, cy + math.sin(ang) * d_px
        ux, uy = math.cos(ang), math.sin(ang)
        nx, ny = -uy, ux
        sz = 14.0 * cam.zoom
        pts = [
            (gx + ux * sz, gy + uy * sz),
            (gx - ux * sz * 0.4 + nx * sz * 0.9, gy - uy * sz * 0.4 + ny * sz * 0.9),
            (gx - ux * sz * 0.4 - nx * sz * 0.9, gy - uy * sz * 0.4 - ny * sz * 0.9),
        ]
        pygame.draw.polygon(r.frame, BLACK, pts)
        pygame.draw.polygon(r.frame, (86, 255, 146), pts)
        pygame.draw.polygon(r.frame, BLACK, pts, max(2, _w(cam, 3)))


# ================================================================================================ 3. ZOMBIE OUTBREAK
@under("zombie_outbreak")
def _zo_under(r, cam, fi, zone, t_anim, play_t):
    h = float(zone.get("zo_half", 415.0))
    tl = cam.to_screen(-h, -h)
    br = cam.to_screen(h, h)
    rect = pygame.Rect(int(tl[0]), int(tl[1]), max(10, int(br[0] - tl[0])), max(10, int(br[1] - tl[1])))
    # Dark bio-lab containment floor with glowing green hazard grid
    pygame.draw.rect(r.frame, BLACK, rect.inflate(24, 24), border_radius=18)
    pygame.draw.rect(r.frame, (22, 30, 38), rect, border_radius=12)
    step = max(24, int(82 * cam.zoom))
    for gx in range(rect.left + step, rect.right, step):
        pygame.draw.line(r.frame, (32, 54, 48), (gx, rect.top + 8), (gx, rect.bottom - 8), 2)
    for gy in range(rect.top + step, rect.bottom, step):
        pygame.draw.line(r.frame, (32, 54, 48), (rect.left + 8, gy), (rect.right - 8, gy), 2)
    # Radioactive neon-green perimeter trim + center bio-warning ring
    pygame.draw.rect(r.frame, (72, 238, 86), rect, max(4, _w(cam, 7)), border_radius=12)
    cx, cy = cam.to_screen(0.0, 0.0)
    pygame.draw.circle(r.frame, (52, 138, 62), (int(cx), int(cy)), int(95 * cam.zoom), max(3, _w(cam, 5)))
    # Glowing bio-canister pillars
    for px, py, pr in zone.get("zo_pillars") or ():
        sp = cam.to_screen(px, py)
        rr = pr * cam.zoom
        pygame.draw.circle(r.frame, BLACK, sp, rr + _w(cam, 5))
        pygame.draw.circle(r.frame, (44, 62, 68), sp, rr)
        pygame.draw.circle(r.frame, (96, 255, 86), sp, rr * 0.58)
        pygame.draw.circle(r.frame, (215, 255, 195), (sp[0] - rr * 0.18, sp[1] - rr * 0.18), max(2.0, rr * 0.22))


# ================================================================================================ 4. CROWN COLOSSEUM
@under("crown_colosseum")
def _cc_under(r, cam, fi, zone, t_anim, play_t):
    cx, cy = cam.to_screen(0.0, 0.0)
    rad = float(zone.get("cc_r", 420.0)) * cam.zoom
    # Royal marble & gold circular colosseum floor
    pygame.draw.circle(r.frame, BLACK, (int(cx), int(cy)), int(rad + _w(cam, 12)))
    pygame.draw.circle(r.frame, (52, 44, 88), (int(cx), int(cy)), int(rad))
    pygame.draw.circle(r.frame, (68, 58, 112), (int(cx), int(cy)), int(rad * 0.76))
    pygame.draw.circle(r.frame, (255, 206, 48), (int(cx), int(cy)), int(rad * 0.76), _w(cam, 4))
    pygame.draw.circle(r.frame, (255, 214, 68), (int(cx), int(cy)), int(rad * 0.22), _w(cam, 4))

    # Glowing speed-boost pads
    for px, py, pr in zone.get("cc_pads") or ():
        sp = cam.to_screen(px, py)
        pr_s = pr * cam.zoom
        pulse = 0.85 + 0.15 * math.sin(t_anim * 9.0)
        pygame.draw.circle(r.frame, (28, 118, 168), sp, pr_s)
        pygame.draw.circle(r.frame, (72, 238, 255), sp, pr_s * pulse, max(2, _w(cam, 4)))
        pygame.draw.circle(r.frame, (215, 254, 255), sp, pr_s * 0.32)

    # Guarded golden perimeter arcs
    for arc in zone.get("cc_arcs") or ():
        spts = [cam.to_screen(ax, ay) for ax, ay in arc]
        if len(spts) >= 2:
            pygame.draw.lines(r.frame, BLACK, False, spts, _w(cam, 26))
            pygame.draw.lines(r.frame, (255, 204, 42), False, spts, _w(cam, 16))
            pygame.draw.lines(r.frame, (255, 244, 175), False, spts, max(2, _w(cam, 5)))

    # Gilded colosseum pillars
    for px, py, pr in zone.get("cc_pillars") or ():
        sp = cam.to_screen(px, py)
        rr = pr * cam.zoom
        pygame.draw.circle(r.frame, BLACK, sp, rr + _w(cam, 5))
        pygame.draw.circle(r.frame, (242, 188, 36), sp, rr)
        pygame.draw.circle(r.frame, (255, 240, 156), (sp[0] - rr * 0.22, sp[1] - rr * 0.22), rr * 0.52)


@over("crown_colosseum")
def _cc_over(r, cam, fi, zone, t_anim, play_t):
    # If the crown is loose on the floor, draw a gleaming pulsing pickup crown!
    if zone.get("crown_holder") is None and zone.get("crown_pos"):
        cpx, cpy = zone["crown_pos"]
        sx, sy = cam.to_screen(cpx, cpy)
        pulse = (32.0 + 10.0 * math.sin(t_anim * 10.0)) * cam.zoom
        pygame.draw.circle(r.frame, (255, 214, 48), (int(sx), int(sy)), int(pulse), max(2, _w(cam, 4)))
        balls.draw_leader_crown(r.frame, sx, sy + 10.0 * cam.zoom, cam.zoom * 1.45, t_anim)
