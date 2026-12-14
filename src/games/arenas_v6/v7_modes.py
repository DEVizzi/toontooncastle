"""v7 signature match formats (registered via arena_kit):

  king_of_the_ring  King of the Ring      1v1 rapid gauntlet ladder: all 10 league heroes, 2 fighters in the ring at once;
                                          winner stays on with a live win-streak until all challengers fall!
  rotating_cage     Escape Rotating Cage  Locked 9:16 arcade machine: 3 concentric spinning neon rings with exit gaps +
                                          expanding danger core; first ball to escape the outer ring wins!
  zombie_outbreak   Zombie Outbreak       Enclosed bio-lab arena built for Zombie Infection: Patient Zero hunts & infects
                                          survivors until 1v9 turns into 9v1; last uninfected survivor wins!
  crown_colosseum   Crown Colosseum       Royal top-down colosseum with speed pads & pillars built for Hold the Crown:
                                          grab the glowing crown, juke all 9 hunters, and hold for 7.0 s to win!
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

import pymunk

from src.games.arena_kit import SIDE, TOP, FixedScreen, V6Top, kin_body, kin_circle, register, zap

if TYPE_CHECKING:
    from src.physics.engine import Contestant, Prop


# ================================================================================================ 1. KING OF THE RING
@register(
    "king_of_the_ring", TOP, "King of the Ring", "1v1 gauntlet ladder where winner stays on",
    quips=("Two balls enter. Winner stays on!", "Nine bouts. Zero mercy. Who runs the table?"),
    goals=("king_of_the_ring",), hazards=(), twists=(), weight=1.6,
)
class KingOfTheRing(V6Top):
    """Compact octagonal gladiator ring. All 10 league heroes compete in rapid 1v1 bouts: winner stays on with a
    live streak counter while the next challenger drops in immediately. Produces a full 1-10 league ranking."""
    no_shrink = True
    no_quake = True
    true_finish = True
    rules = {"first_blood_s": 5.5, "max_s": 42.0}
    R_START = 278.0
    R_MIN = 118.0

    def build(self):
        sim = self.sim
        self.ring_r = self.R_START
        self.spawn_r = 120.0
        self._roster_ready = False
        self.champ_key: str | None = None
        self.chal_key: str | None = None
        self.waiting: list[str] = []
        self.active_keys: set[str] = set()
        self.streaks: dict[str, int] = {}
        self.bout_num = 1
        self.total_bouts = 9
        self.bout_t = 0.0
        self.shock_t = -9.0
        self.swap_flash_t = -9.0
        self.last_ko_text = ""

        # 4 lively corner bumpers on the ring perimeter (retracted as ring shrinks)
        self.posts: list[tuple[Prop, float]] = []
        for i in range(4):
            ang = math.pi / 4 + i * math.pi / 2
            p = kin_circle(sim, (math.cos(ang) * self.ring_r * 0.82, math.sin(ang) * self.ring_r * 0.82),
                           16.0, "kotr_post", material="bumper")
            self.posts.append((p, ang))

        sim.walkable = lambda x, y: math.hypot(x, y) <= self.ring_r
        sim.hooks_frame.append(self._frame)
        self.frame_top(298.0)

    def spawn_points(self, n: int, rng) -> list[tuple[float, float]]:
        pts: list[tuple[float, float]] = [(-108.0, 0.0), (108.0, 0.0)]
        for i in range(max(0, n - 2)):
            # Park waiting challengers spaced far apart off-stage so they never collide or render
            pts.append((9000.0 + i * 220.0, 9000.0))
        return pts[:n]

    def _ensure_roster(self) -> None:
        if self._roster_ready or not self.sim.contestants:
            return
        self._roster_ready = True
        cs = self.sim.contestants
        self.total_bouts = max(1, len(cs) - 1)
        self.champ_key = cs[0].key if len(cs) >= 1 else None
        self.chal_key = cs[1].key if len(cs) >= 2 else None
        self.waiting = [c.key for c in cs[2:]]
        self.active_keys = {k for k in (self.champ_key, self.chal_key) if k}
        for c in cs:
            self.streaks[c.key] = 0

    def is_active(self, c: "Contestant") -> bool:
        self._ensure_roster()
        return c.key in self.active_keys

    def opponent_of(self, c: "Contestant") -> "Contestant | None":
        self._ensure_roster()
        for k in self.active_keys:
            if k != c.key:
                o = self.sim.by_key.get(k)
                if o is not None and o.alive:
                    return o
        return None

    def edge_vector(self, x: float, y: float) -> tuple[float, float, float]:
        d = math.hypot(x, y) or 1.0
        return max(0.0, self.ring_r - d), x / d, y / d

    def _next_challenger(self, winner: "Contestant", loser_key: str) -> None:
        self.streaks[winner.key] = self.streaks.get(winner.key, 0) + 1
        self.champ_key = winner.key
        winner.stun = 0.0
        winner.body.velocity = (winner.body.velocity.x * 0.25, winner.body.velocity.y * 0.25)
        winner.body.angular_velocity *= 0.25
        # Pull reigning champ cleanly toward the left side of the reset ring
        winner.body.position = (-95.0, self.sim.rng.uniform(-24.0, 24.0))
        self.ring_r = self.R_START
        self.bout_t = 0.0
        self.swap_flash_t = self.sim.t
        self.last_ko_text = f"{winner.name.upper()} STAYS ON!"
        if self.waiting:
            nxt_key = self.waiting.pop(0)
            nxt = self.sim.by_key[nxt_key]
            nxt.body.position = (108.0, self.sim.rng.uniform(-28.0, 28.0))
            nxt.body.velocity = (-135.0, self.sim.rng.uniform(-40.0, 40.0))
            nxt.body.angular_velocity = 0.0
            nxt.stun = 0.0
            self.chal_key = nxt_key
            self.active_keys = {winner.key, nxt_key}
            self.bout_num += 1
            self.sim.event("kotr_bout", [winner.key, nxt_key], (0.0, 0.0),
                           bout=self.bout_num, streak=self.streaks[winner.key], knocked_out=loser_key)
        else:
            self.chal_key = None
            self.active_keys = {winner.key}

    def _frame(self, t: float) -> None:
        self._ensure_roster()
        sim = self.sim
        # Check if one of the active duo just got knocked out
        living_active = [sim.by_key[k] for k in list(self.active_keys) if k in sim.by_key and sim.by_key[k].alive]
        dead_active = [k for k in list(self.active_keys) if k in sim.by_key and not sim.by_key[k].alive]
        if dead_active and len(living_active) == 1:
            self._next_challenger(living_active[0], dead_active[0])
            living_active = [sim.by_key[k] for k in list(self.active_keys) if k in sim.by_key and sim.by_key[k].alive]
        elif len(living_active) == 0 and self.waiting:
            # Rare double ring-out: bring the next two waiting heroes in immediately
            a_k = self.waiting.pop(0)
            a = sim.by_key[a_k]
            a.body.position = (-100.0, 0.0)
            a.body.velocity = (110.0, 0.0)
            self.champ_key = a_k
            if self.waiting:
                b_k = self.waiting.pop(0)
                b = sim.by_key[b_k]
                b.body.position = (100.0, 0.0)
                b.body.velocity = (-110.0, 0.0)
                self.chal_key = b_k
                self.active_keys = {a_k, b_k}
                self.bout_num += 1
            else:
                self.chal_key = None
                self.active_keys = {a_k}
            self.ring_r = self.R_START
            self.bout_t = 0.0
            living_active = [sim.by_key[k] for k in list(self.active_keys) if sim.by_key[k].alive]

        if len(living_active) == 2:
            self.bout_t += 1.0 / 30.0
            # Fast bout ring shrink so every 1v1 resolves in ~1.5-2.6 s (all 9 bouts fit cleanly in 15-22 s!)
            shrink_spd = 52.0 if self.bout_t < 2.0 else 92.0
            self.ring_r = max(self.R_MIN, self.ring_r - shrink_spd / 30.0)
            # Aggressive clash boost: nudge the two duelists hard into each other so hits send sparks flying!
            a, b = living_active[0], living_active[1]
            dx, dy = b.pos[0] - a.pos[0], b.pos[1] - a.pos[1]
            dist = math.hypot(dx, dy) or 1.0
            if dist > a.radius + b.radius + 14.0:
                ux, uy = dx / dist, dy / dist
                f_clash = 560.0 + 180.0 * min(2.0, self.bout_t)
                sim.push(a, ux * f_clash * a.body.mass, uy * f_clash * a.body.mass)
                sim.push(b, -ux * f_clash * b.body.mass, -uy * f_clash * b.body.mass)
            # Periodic ring shockwave if a bout drags past 2.2 s -> explosive knockback outward!
            if self.bout_t >= 2.2 and (t - self.shock_t) >= 0.85:
                self.shock_t = t
                for f_c in living_active:
                    fx, fy = f_c.pos
                    fd = math.hypot(fx, fy) or 1.0
                    # Lighter bias outward from center + slight spin so one gets ring-out cleanly
                    boost = 330.0 + 95.0 * (self.bout_t - 2.0)
                    zap(sim, f_c, (fx / fd) * boost, (fy / fd) * boost, stun=0.18, name="ring_shock")

        # Update corner bumper positions to match current ring_r
        for prop, ang in self.posts:
            pr = max(self.R_MIN * 0.78, self.ring_r * 0.84)
            prop.body.position = (math.cos(ang) * pr, math.sin(ang) * pr)

        sim.zones.update(
            kotr_r=round(self.ring_r, 1),
            kotr_champ=self.champ_key,
            kotr_chal=self.chal_key,
            kotr_bout=self.bout_num,
            kotr_total=self.total_bouts,
            kotr_streak=int(self.streaks.get(self.champ_key or "", 0)),
            kotr_waiting=len(self.waiting),
            kotr_shock=max(0.0, 1.0 - (t - self.shock_t) / 0.35),
            kotr_swap=max(0.0, 1.0 - (t - self.swap_flash_t) / 0.45),
        )


# ================================================================================================ 2. ESCAPE ROTATING CAGE
@register(
    "rotating_cage", SIDE, "Escape the Rotating Cage", "3 concentric spinning neon rings with exit gaps",
    quips=("Three spinning rings. One tiny gap!", "Bounce through all three rings to escape!"),
    goals=("reach_finish",), hazards=(), twists=("low_gravity", "heavy_gravity"), weight=1.6,
)
class RotatingCage(FixedScreen):
    """Locked 9:16 single-screen viral physics format: 3 nested concentric kinematic rings rotate in alternating
    directions, each with one glowing exit gap. First ball to escape past the outer ring WINS! An expanding red laser
    core in the center slowly eliminates balls that stay trapped too long."""
    RECT = (0.0, 0.0, 1080.0, 1500.0)
    CX, CY = 540.0, 740.0
    ESCAPE_R = 456.0
    rules = {"first_blood_s": 8.0, "max_s": 28.0}

    def build(self):
        self.setup_screen()
        sim, r = self.sim, self.sim.rng
        self.rings: list[dict] = []
        specs = (
            (196.0, math.radians(74.0), r.choice((-1.0, 1.0)) * r.uniform(1.18, 1.48), 0),
            (304.0, math.radians(60.0), r.choice((-1.0, 1.0)) * r.uniform(0.95, 1.25), 1),
            (412.0, math.radians(48.0), r.choice((-1.0, 1.0)) * r.uniform(0.85, 1.15), 2),
        )
        # Ensure alternating spin directions and staggered initial gap angles so gaps never line up at t=0
        d0 = 1.0 if r.random() < 0.5 else -1.0
        base_a = r.uniform(0.0, 2 * math.pi)
        for idx, (rad, gap, spd_abs, col_i) in enumerate(specs):
            spd = abs(spd_abs) * (d0 if idx % 2 == 0 else -d0)
            a0 = base_a + idx * 2.15 + r.uniform(-0.25, 0.25)
            body = kin_body(sim, (self.CX, self.CY))
            body.angle = a0
            n_seg = 24
            step = 2 * math.pi / n_seg
            shapes: list[pymunk.Shape] = []
            half_gap = gap * 0.5
            for k in range(n_seg):
                am = -math.pi + (k + 0.5) * step
                if abs(am) < half_gap:
                    continue
                aa = -math.pi + k * step
                ab = -math.pi + (k + 1) * step
                seg = pymunk.Segment(body, (math.cos(aa) * rad, math.sin(aa) * rad),
                                     (math.cos(ab) * rad, math.sin(ab) * rad), 8.5)
                seg.elasticity = 0.94
                seg.friction = 0.18
                shapes.append(seg)
            prop = sim.add_prop(body, shapes, f"rc_ring_{col_i}", material="bouncy")
            self.rings.append({"prop": prop, "r": rad, "gap": gap, "spd": spd, "col": col_i})

        # Keep balls bouncing energetically inside the cage; gentle outer catch walls far outside ESCAPE_R
        self.core_r = 0.0
        self._hop_cd = 0.0
        sim.hooks_step.append(self._step)
        sim.hooks_frame.append(self._frame)
        self._push_zone()

    def spawn_points(self, n: int, rng) -> list[tuple[float, float]]:
        pts = []
        for i in range(n):
            ring_i = 0 if i < 4 else 1
            r_sp = 54.0 if ring_i == 0 else 124.0
            a = (i * 2 * math.pi / max(1, 4 if ring_i == 0 else max(1, n - 4))) + rng.uniform(-0.14, 0.14)
            pts.append((self.CX + math.cos(a) * r_sp, self.CY + math.sin(a) * r_sp))
        return pts

    def progress(self, c: "Contestant") -> float:
        d = math.hypot(c.pos[0] - self.CX, c.pos[1] - self.CY)
        layer = sum(1 for rg in self.rings if d > rg["r"] + 12.0)
        return layer * 500.0 + d

    def at_finish(self, c: "Contestant") -> bool:
        return math.hypot(c.pos[0] - self.CX, c.pos[1] - self.CY) >= self.ESCAPE_R

    def drive_dir(self, c: "Contestant") -> float:
        # Roll toward whichever side of the current ring's exit gap is nearer
        x, y = c.pos
        d = math.hypot(x - self.CX, y - self.CY)
        target_ring = next((rg for rg in self.rings if d < rg["r"] + 14.0), self.rings[-1])
        gap_ang = target_ring["prop"].body.angle  # gap is centered at local angle 0
        gx = self.CX + math.cos(gap_ang) * target_ring["r"]
        return 1.0 if gx >= x else -1.0

    def jump_hint(self, c: "Contestant"):
        # Hop enthusiastically inside the rings so balls bounce up toward upper gaps!
        if c.pos[1] > self.CY + 40 and self.sim.rng.random() < 0.24:
            return True
        return None

    def _step(self, dt: float) -> None:
        mult = self.sim.speed_mult
        for rg in self.rings:
            b = rg["prop"].body
            w = rg["spd"] * mult
            b.angular_velocity = w
            b.angle += w * dt

    def _push_zone(self) -> None:
        self.sim.zones.update(
            rc_cx=self.CX,
            rc_cy=self.CY,
            rc_escape_r=self.ESCAPE_R,
            rc_core_r=round(self.core_r, 1),
            rc_rings=[(round(rg["r"], 1), round(float(rg["prop"].body.angle), 4), round(rg["gap"], 4), rg["col"])
                      for rg in self.rings],
        )

    def _frame(self, t: float) -> None:
        sim = self.sim
        # Keep energy high inside the spinning rings (prevents balls settling dead at the bottom of a ring)
        for c in sim.alive():
            dx, dy = c.pos[0] - self.CX, c.pos[1] - self.CY
            d = math.hypot(dx, dy)
            spd = math.hypot(c.body.velocity.x, c.body.velocity.y)
            if spd < 190.0 and d < self.ESCAPE_R:
                # Lively bounce kick upward & slightly tangential
                c.body.apply_impulse_at_world_point(
                    ((sim.rng.uniform(-140.0, 140.0)) * c.body.mass, -290.0 * c.body.mass), c.body.position
                )
        # Expanding crimson danger core after t = 4.2 s eliminates balls trapped near the center!
        if t >= 4.2:
            rate = 14.0 if t < 11.0 else (24.0 if t < 16.0 else 36.0)
            self.core_r = min(self.rings[-1]["r"] - 18.0, self.core_r + rate / 30.0)
            for c in sim.alive():
                d = math.hypot(c.pos[0] - self.CX, c.pos[1] - self.CY)
                if d <= self.core_r + c.radius * 0.55:
                    self.kill(c, "laser_core")
        self._push_zone()


# ================================================================================================ 3. ZOMBIE OUTBREAK
@register(
    "zombie_outbreak", TOP, "Zombie Outbreak", "neon bio-lab containment arena where infection spreads on contact",
    quips=("Patient Zero is loose! Run!", "One touch and you turn green. Don't get bit!"),
    goals=("zombie_infection",), hazards=(), twists=("speed_boost_zones", "slippery_floor"), weight=1.6,
)
class ZombieOutbreak(V6Top):
    """Enclosed neon bio-lab arena: bouncy containment walls keep every hero inside so the entire match is a
    frantic 1v9 -> 9v1 zombie tag chase around glowing bio-barricades and bumpers."""
    no_shrink = True
    no_quake = True
    rules = {"first_blood_s": 6.5, "max_s": 28.0}

    def build(self):
        sim = self.sim
        self.half = 415.0
        self.spawn_r = 285.0
        h = self.half
        # Bouncy perimeter containment walls (no random edge falls — pure infection survival!)
        corners = [(-h, -h), (h, -h), (h, h), (-h, h)]
        for i in range(4):
            sim.static_segment(corners[i], corners[(i + 1) % 4], "bouncy", radius=14.0)
            sim.statics[-1]["type"] = "v7_hidden"
        # 4 glowing bio-pillars for juking zombies
        pillars = [(-175.0, -175.0, 36.0), (175.0, -175.0, 36.0), (-175.0, 175.0, 36.0), (175.0, 175.0, 36.0)]
        for px, py, pr in pillars:
            sim.static_circle((px, py), pr, "bumper")
            sim.statics[-1]["type"] = "v7_hidden"
        sim.walkable = lambda x, y: abs(x) <= h + 40 and abs(y) <= h + 40
        sim.zones.update(zo_half=h, zo_pillars=pillars)
        self.frame_top(h + 15.0)

    def spawn_points(self, n: int, rng) -> list[tuple[float, float]]:
        pts = []
        for i in range(n):
            a = 2 * math.pi * i / max(1, n) + rng.uniform(-0.1, 0.1)
            pts.append((math.cos(a) * 290.0, math.sin(a) * 290.0))
        return pts

    def edge_vector(self, x: float, y: float) -> tuple[float, float, float]:
        # Mild wall awareness so survivors bounce smoothly off lab walls instead of hugging corners
        h = self.half - 24.0
        dx = h - abs(x)
        dy = h - abs(y)
        if dx < dy:
            return max(0.0, dx), (1.0 if x >= 0 else -1.0), 0.0
        return max(0.0, dy), 0.0, (1.0 if y >= 0 else -1.0)


# ================================================================================================ 4. CROWN COLOSSEUM
@register(
    "crown_colosseum", TOP, "Crown Colosseum", "gilded arena where all 9 balls hunt the glowing Crown Holder",
    quips=("Grab the crown. Everybody wants it!", "Hold the crown for 7 seconds and you win!"),
    goals=("hold_the_crown",), hazards=(), twists=("speed_boost_zones", "slippery_floor"), weight=1.6,
)
class CrownColosseum(V6Top):
    """Circular gilded colosseum with 4 bounce walls, 4 tight edge KO gates, 4 marble pillars, and 4 speed-boost
    strips so the Crown Holder can make wild jukes while 9 rivals hunt them down."""
    no_shrink = True
    no_quake = True
    rules = {"first_blood_s": 8.0, "max_s": 28.0}

    def build(self):
        sim = self.sim
        self.R = 420.0
        self.spawn_r = 285.0
        # 4 guarded curved wall arcs covering most of the perimeter (with 4 narrow ring-out gaps!)
        wall_arcs = []
        for q in range(4):
            a_center = q * math.pi / 2 + math.pi / 4
            span = math.radians(66.0)
            n_sub = 6
            pts = []
            for k in range(n_sub + 1):
                a = a_center - span / 2 + span * k / n_sub
                pts.append((math.cos(a) * self.R, math.sin(a) * self.R))
            for k in range(n_sub):
                sim.static_segment(pts[k], pts[k + 1], "bouncy", radius=12.0)
                sim.statics[-1]["type"] = "v7_hidden"
            wall_arcs.append(pts)
        pillars = [(-170.0, -170.0, 30.0), (170.0, -170.0, 30.0), (-170.0, 170.0, 30.0), (170.0, 170.0, 30.0)]
        for px, py, pr in pillars:
            sim.static_circle((px, py), pr, "bumper")
            sim.statics[-1]["type"] = "v7_hidden"
        # 4 speed boost pads midway along cardinal axes
        self.pads = [(0.0, -245.0, 56.0), (245.0, 0.0, 56.0), (0.0, 245.0, 56.0), (-245.0, 0.0, 56.0)]
        sim.surface_mods.append(self._pad_boost)
        sim.walkable = lambda x, y: math.hypot(x, y) <= self.R + 18.0
        sim.zones.update(cc_r=self.R, cc_pillars=pillars, cc_pads=self.pads, cc_arcs=wall_arcs)
        self.frame_top(self.R + 15.0)

    def _pad_boost(self, c: "Contestant") -> float:
        x, y = c.pos
        for px, py, pr in self.pads:
            if math.hypot(x - px, y - py) <= pr:
                return 1.48
        return 1.0

    def spawn_points(self, n: int, rng) -> list[tuple[float, float]]:
        pts = []
        for i in range(n):
            a = 2 * math.pi * i / max(1, n) + rng.uniform(-0.08, 0.08)
            pts.append((math.cos(a) * 295.0, math.sin(a) * 295.0))
        return pts

    def edge_vector(self, x: float, y: float) -> tuple[float, float, float]:
        d = math.hypot(x, y) or 1.0
        return max(0.0, self.R - d), x / d, y / d
