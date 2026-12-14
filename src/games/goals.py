"""Goals (§11.2). Each goal decides the leader, the winner, a forced resolution (tie-break) and TOP_DOWN targets."""
from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from src.config import TIMELINE
from src.games.base import SIDE

if TYPE_CHECKING:
    from src.physics.engine import Contestant, Sim


class Goal:
    key = ""

    def __init__(self, sim: "Sim") -> None:
        self.sim = sim
        self.qualified = False

    # ---- ranking helpers
    def tiebreak(self, c: "Contestant") -> float:
        """Higher is better: arena progress / distance along course (SIDE) or closeness to centre (TOP)."""
        if hasattr(self.sim.arena, "progress"):
            return float(self.sim.arena.progress(c))
        if self.sim.mode == SIDE:
            return c.pos[0]
        cx, cy = self.sim.arena.center
        return -math.hypot(c.pos[0] - cx, c.pos[1] - cy)

    def score(self, c: "Contestant") -> float:
        return self.tiebreak(c)

    def ranking(self) -> list[str]:
        alive = sorted(self.sim.alive(), key=self.score, reverse=True)
        dead = sorted((c for c in self.sim.contestants if not c.alive), key=lambda c: c.eliminated_at or 0, reverse=True)
        return [c.key for c in alive] + [c.key for c in dead]

    def leader(self) -> str | None:
        heroes = [c for c in self.sim.alive() if c.is_hero] or self.sim.alive()
        return max(heroes, key=self.score).key if heroes else None

    def declare(self, key: str, t: float, how: str) -> None:
        if self.sim.winner:
            return
        if getattr(self.sim.arena, "true_finish", False) and len(self.sim.alive()) > 1 and how != "tiebreak":
            return                         # v3.3: Rotating Disc only ends at genuine ALIVE: 1
        if getattr(self.sim, "single_winner", False) and len(self.sim.alive()) > 1 and how not in ("finish", "cap", "survivor", "crown"):
            self.sim.start_sudden_death(t)  # v6: never crown a ball while rivals live - SUDDEN DEATH until ALIVE: 1
            return
        if getattr(self.sim, "single_winner", False) and how == "finish":
            for c in [o for o in self.sim.alive() if o.key != key]:
                self.sim.eliminate(c, "left_behind")   # finish line crossed: everyone still on course is OUT
        self.sim.winner = key
        self.sim.resolved_at = t
        self.sim.event("win", [key], self.sim.by_key[key].pos, how=how, podium=self.ranking()[:3])

    def force_resolve(self, t: float, hard: bool = False) -> None:
        alive = self.sim.alive()
        if alive:
            how = "tiebreak" if hard else "forced"
            if hard and getattr(self.sim, "single_winner", False):
                how = "cap"                # safety net only (sudden death normally ends it long before)
            self.declare(max(alive, key=self.score).key, t, how)

    def target(self, c: "Contestant") -> tuple[float, float]:
        """Personal anchor around the centre (so the crowd doesn't pile onto one spot); aggressive ones go central."""
        cx, cy = self.sim.arena.center
        h = (sum(map(ord, c.key)) * 2654435761) % 1000 / 1000
        a = h * 2 * math.pi + self.sim.t * (0.45 + 0.4 * h) * (1 if h > 0.5 else -1)   # keep the crowd moving
        base = getattr(self.sim.arena, "spawn_r", 250)
        # extras mill about near the rim (fodder); heroes fight for the middle
        rad = base * (self.sim.cfg["extras"]["mill_radius"] * self.sim.edge_k if c.extra is not None
                      else 0.5 * (1 - 0.6 * c.behaviour.aggression))
        return cx + math.cos(a) * rad, cy + math.sin(a) * rad

    def update(self, t: float) -> None:
        r = self.sim.recipe
        if r.two_stage and not self.qualified and t >= TIMELINE.two_stage_qualifier_s:
            self.qualified = True
            keep = set(self.ranking()[: TIMELINE.two_stage_survivors])
            for c in self.sim.alive():
                if c.key not in keep:
                    self.sim.eliminate(c, "qualifier")
            self.sim.event("stage_final", [], None, survivors=sorted(keep))
        self.check(t)
        fx = self.sim.finish_x
        at_fin = getattr(self.sim.arena, "at_finish", None)
        if (self.sim.mode == SIDE and fx is not None and not self.sim.winner and self.key != "reach_finish"
                and any((at_fin(c) if at_fin else c.pos[0] >= fx) for c in self.sim.alive())):
            self.force_resolve(t)          # nobody stalls against the end wall: the course is over
        alive = self.sim.alive()
        if len(alive) == 1 and not self.sim.winner:
            if self.sim.mode == SIDE:
                self.declare(alive[0].key, t, "last_standing")
            else:
                if getattr(self, "_win_wait_t", None) is None:
                    self._win_wait_t = t
                if t - self._win_wait_t >= self.sim.cfg["victory_delay_s"]:
                    self.declare(alive[0].key, t, "last_standing")
        elif not alive and not self.sim.winner:
            last = max(self.sim.contestants, key=lambda c: c.eliminated_at or 0)
            self.declare(last.key, t, "last_eliminated")

    def check(self, t: float) -> None:
        pass

    def zone_state(self) -> dict[str, Any]:
        return {}


class ReachFinish(Goal):
    key = "reach_finish"

    def check(self, t: float) -> None:
        fx = self.sim.finish_x
        at_fin = getattr(self.sim.arena, "at_finish", None)
        for c in self.sim.alive():
            reached = at_fin(c) if at_fin else (fx is not None and c.pos[0] >= fx)
            if not c.finished and reached:
                c.finished = True
                self.sim.event("finish", [c.key], c.pos)
                if not self.sim.winner:
                    self.declare(c.key, t, "finish")


class LastOneStanding(Goal):
    key = "last_one_standing"

    def target(self, c):
        others = [o for o in self.sim.alive() if o is not c]
        if others and (self.sim.overtime or len(others) <= 3) and c.is_hero:
            x, y = c.pos
            return min(others, key=lambda o: math.hypot(o.pos[0] - x, o.pos[1] - y)).pos
        return super().target(c)


class SurviveTimer(Goal):
    key = "survive_timer"

    def __init__(self, sim):
        super().__init__(sim)
        self.limit = sim.recipe.params.setdefault("timer", round(sim.rng.uniform(*sim.cfg["goal_timers"]["survive_s"]), 1))

    def check(self, t: float) -> None:
        if t >= self.limit:
            alive = self.sim.alive()
            if alive:
                self.declare(max(alive, key=self.score).key, t, "timer")

    def zone_state(self):
        return {"timer": max(0.0, self.limit - self.sim.t)}


class CollectItems(Goal):
    key = "collect_items"

    def __init__(self, sim):
        super().__init__(sim)
        self.items: list[list[float]] = []
        self.limit = sim.recipe.params.setdefault("timer", round(sim.rng.uniform(*sim.cfg["goal_timers"]["collect_s"]), 1))
        self.next_spawn = 0.0

    def _spawn(self, near: tuple[float, float] | None = None) -> None:
        r = self.sim.rng
        if self.sim.mode == SIDE:
            base = max((c.pos[0] for c in self.sim.alive()), default=600.0)
            pits = getattr(self.sim.arena, "pits", [])
            x = near[0] if near else base + r.uniform(140, 620)
            for _ in range(12):
                cand = near[0] + r.uniform(-50, 50) if near else base + r.uniform(130, 640)
                if self.sim.finish_x is not None:
                    cand = min(cand, self.sim.finish_x - 160.0)
                if not any(p0 - 20 <= cand <= p1 + 20 for p0, p1 in pits):
                    x = cand
                    break
            y = self.sim.arena.ground_y_at(x) - r.uniform(38, 115)
        else:
            k = max(0.45, self.sim.edge_k)
            x, y = 0.0, 0.0
            for _ in range(20):
                a, d = r.uniform(0, 2 * math.pi), r.uniform(0, 310 * k)
                x, y = math.cos(a) * d, math.sin(a) * d
                if self.sim.walkable is None or self.sim.walkable(x / k, y / k):
                    break
            if near:
                x, y = near[0] + r.uniform(-40, 40), near[1] + r.uniform(-40, 40)
        self.items.append([x, y])

    def check(self, t: float) -> None:
        if t >= self.next_spawn and len(self.items) < 8:
            self._spawn()
            self.next_spawn = t + 0.95 / self.sim.speed_mult
        for c in self.sim.alive():
            x, y = c.pos
            for it in list(self.items):
                if math.hypot(it[0] - x, it[1] - y) < c.radius + 22:
                    self.items.remove(it)
                    c.score += 1
                    self.sim.event("collect", [c.key], c.pos, total=c.score)
        for c in self.sim.contestants:
            if not c.alive and c.score > 0 and c.elim_pos and not getattr(c, "_dropped", False):
                c._dropped = True  # type: ignore[attr-defined]
                drop = int(c.score // 2)
                c.score -= drop
                for _ in range(drop):
                    self._spawn(near=c.elim_pos)
        if t >= self.limit:
            alive = self.sim.alive()
            if alive:
                self.declare(max(alive, key=self.score).key, t, "items")

    def score(self, c):
        return c.score * 10000 + self.tiebreak(c)

    def target(self, c):
        if not self.items:
            return super().target(c)
        x, y = c.pos
        return min(((i[0], i[1]) for i in self.items), key=lambda p: math.hypot(p[0] - x, p[1] - y))

    def direction(self, c):
        return 1.0

    def zone_state(self):
        return {
            "items": [tuple(i) for i in self.items],
            "scores": {c.key: int(c.score) for c in self.sim.contestants if c.score},
            "goal_timer": max(0.0, self.limit - self.sim.t),
        }


class HoldAZone(Goal):
    key = "hold_a_zone"

    def __init__(self, sim):
        super().__init__(sim)
        self.r = 110.0
        self.phase = sim.rng.uniform(0, 6.28)
        self.need = float(sim.cfg["goal_timers"]["zone_hold_s"])

    def center(self) -> tuple[float, float]:
        t = self.sim.t
        k = self.sim.edge_k
        return math.cos(t * 0.48 + self.phase) * 115 * k, math.sin(t * 0.62 + self.phase) * 105 * k

    def check(self, t: float) -> None:
        zx, zy = self.center()
        inside = [c for c in self.sim.alive() if math.hypot(c.pos[0] - zx, c.pos[1] - zy) < self.r]
        if len(inside) == 1:          # uncontested hill: full capture speed
            c = inside[0]
            c.score += 1.0 / 30.0
            if c.score >= self.need:
                self.declare(c.key, t, "zone")
        elif len(inside) > 1:         # contested hill: closest ball to dead-centre ticks at 0.65x
            c = min(inside, key=lambda o: math.hypot(o.pos[0] - zx, o.pos[1] - zy))
            c.score += 0.65 / 30.0
            if c.score >= self.need:
                self.declare(c.key, t, "zone")

    def score(self, c):
        return c.score * 10000 + self.tiebreak(c)

    def target(self, c):
        return self.center()

    def zone_state(self):
        return {
            "zone": (*self.center(), self.r),
            "zone_need": self.need,
            "scores": {c.key: round(c.score, 2) for c in self.sim.contestants if c.score},
        }


class PushOthersOut(Goal):
    key = "push_others_out"

    def check(self, t: float) -> None:
        for e in self.sim.events:
            if e.kind == "elimination" and len(e.actors) > 1 and not e.data.get("_counted"):
                e.data["_counted"] = True
                self.sim.by_key[e.actors[1]].score += 1

    def score(self, c):
        return c.score * 10000 + self.tiebreak(c)

    def target(self, c):
        # chase the nearest rival toward the edge
        x, y = c.pos
        others = [o for o in self.sim.alive() if o is not c]
        if not others or c.behaviour.aggression < 0.3:
            return super().target(c)
        o = min(others, key=lambda o: math.hypot(o.pos[0] - x, o.pos[1] - y))
        return o.pos

    def zone_state(self):
        return {"scores": {c.key: c.score for c in self.sim.contestants if c.score}}


class HotPotatoBomb(Goal):
    key = "hot_potato_bomb"

    def __init__(self, sim):
        super().__init__(sim)
        self.holder: str | None = None
        self.next_pop = sim.cfg["goal_timers"]["bomb_pop_s"][0]
        self.pass_cd = 0.0

    def _give(self, key: str | None) -> None:
        self.holder = key

    def check(self, t: float) -> None:
        alive = self.sim.alive()
        if self.holder is None or not self.sim.by_key[self.holder].alive:
            if alive:
                self._give(self.sim.rng.choice(alive).key)
        self.pass_cd -= 1 / 30
        h = self.sim.by_key.get(self.holder) if self.holder else None
        if h and self.pass_cd <= 0:
            for tt, k in reversed(h.contacts):
                if t - tt < 0.1 and self.sim.by_key[k].alive:
                    self._give(k)
                    self.pass_cd = 0.4
                    self.sim.event("bomb_pass", [k, h.key], self.sim.by_key[k].pos)
                    break
        if t >= self.next_pop and h:
            self.sim.event("bomb_pop", [h.key], h.pos)
            self.sim.eliminate(h, "bomb")
            self.holder = None
            self.next_pop = t + self.sim.cfg["goal_timers"]["bomb_pop_s"][1 if self.sim.speed_mult > 1.5 else 0]

    def score(self, c):
        # the bomb holder ranks last; everyone else by the usual course/centre tie-break
        return self.tiebreak(c) - (1e6 if c.key == self.holder else 0)

    def target(self, c):
        x, y = c.pos
        if c.key == self.holder:
            others = [o for o in self.sim.alive() if o is not c]
            if others:
                return min(others, key=lambda o: math.hypot(o.pos[0] - x, o.pos[1] - y)).pos
        elif self.holder:
            hx, hy = self.sim.by_key[self.holder].pos
            d = math.hypot(x - hx, y - hy) or 1.0
            if d > 260:
                return super().target(c)
            # sidestep away from the bomb, but stay on the safe inner part of the arena
            tx, ty = x + (x - hx) / d * 120, y + (y - hy) / d * 120
            cx, cy = self.sim.arena.center
            lim = getattr(self.sim.arena, "spawn_r", 250) * self.sim.edge_k
            r = math.hypot(tx - cx, ty - cy)
            if r > lim:
                tx, ty = cx + (tx - cx) * lim / r, cy + (ty - cy) * lim / r
            return tx, ty
        return super().target(c)

    def zone_state(self):
        return {"bomb": self.holder, "bomb_timer": max(0.0, self.next_pop - self.sim.t)}


class KingOfTheRingGoal(Goal):
    """v7 1v1 Gauntlet Ladder: active fighters aggressively duel each other; ranking = survival order."""
    key = "king_of_the_ring"

    def score(self, c):
        streaks = getattr(self.sim.arena, "streaks", {})
        return streaks.get(c.key, 0) * 1000.0 + self.tiebreak(c)

    def target(self, c):
        opp_fn = getattr(self.sim.arena, "opponent_of", None)
        opp = opp_fn(c) if opp_fn is not None else None
        if opp is not None:
            return opp.pos
        return super().target(c)


class ZombieInfection(Goal):
    """v7 Zombie Infection: 1 ball starts as Patient Zero and infects survivors on contact. 1v9 turns into 9v1;
    the last uninfected hero wins immediately!"""
    key = "zombie_infection"

    def __init__(self, sim):
        super().__init__(sim)
        self.infected: set[str] = set()
        self.infected_order: list[str] = []
        self.bite_cd: dict[str, float] = {}
        self.started = False
        self.limit = 21.0

    def _infect(self, victim: "Contestant", t: float, biter: "Contestant | None" = None) -> None:
        if victim.key in self.infected:
            return
        self.infected.add(victim.key)
        self.infected_order.append(victim.key)
        self.bite_cd[victim.key] = t + 0.30
        if biter is not None:
            self.bite_cd[biter.key] = t + 0.25
            biter.score += 1.0
            dx, dy = victim.pos[0] - biter.pos[0], victim.pos[1] - biter.pos[1]
            d = math.hypot(dx, dy) or 1.0
            victim.body.apply_impulse_at_world_point(
                (dx / d * 190.0 * victim.body.mass, dy / d * 190.0 * victim.body.mass), victim.body.position
            )
            self.sim.event("zombie_bite", [victim.key, biter.key], victim.pos, hero=victim.is_hero, by_hero=biter.is_hero)
        else:
            self.sim.event("zombie_start", [victim.key], victim.pos, hero=victim.is_hero)

    def check(self, t: float) -> None:
        alive = self.sim.alive()
        if not alive:
            return
        if not self.started and t >= 0.65:
            self.started = True
            p0 = self.sim.rng.choice(alive)
            self._infect(p0, t, biter=None)
        if not self.started:
            return

        # Zombies get a crisp speed surge (ramping late so the final 1-2 survivors can't stall forever)
        zombies = [c for c in alive if c.key in self.infected]
        clean = [c for c in alive if c.key not in self.infected]
        surge = 260.0 + 38.0 * max(0.0, t - 4.0)
        for z in zombies:
            if not clean:
                break
            tgt = min(clean, key=lambda o: math.hypot(o.pos[0] - z.pos[0], o.pos[1] - z.pos[1]))
            dx, dy = tgt.pos[0] - z.pos[0], tgt.pos[1] - z.pos[1]
            d = math.hypot(dx, dy) or 1.0
            self.sim.push(z, dx / d * surge * z.body.mass, dy / d * surge * z.body.mass)

        # Spread infection on contact / close graze
        for z in list(zombies):
            if t < self.bite_cd.get(z.key, 0.0):
                continue
            zx, zy = z.pos
            for s in list(clean):
                if s.key in self.infected:
                    continue
                if math.hypot(s.pos[0] - zx, s.pos[1] - zy) <= z.radius + s.radius + 9.0:
                    self._infect(s, t, biter=z)
                    clean = [c for c in alive if c.key not in self.infected]
                    if len(clean) <= 1:
                        break
            if len(clean) <= 1:
                break

        if len(clean) == 1:
            self.declare(clean[0].key, t, "survivor")
        elif len(clean) == 0 and self.infected_order:
            self.declare(self.infected_order[-1], t, "survivor")
        elif t >= self.limit and clean:
            # Farthest clean survivor from nearest zombie wins on timer
            best = max(clean, key=lambda c: min((math.hypot(c.pos[0] - z.pos[0], c.pos[1] - z.pos[1]) for z in zombies), default=0.0))
            self.declare(best.key, t, "survivor")

    def score(self, c):
        if not c.alive:
            return -1e6 + (c.eliminated_at or 0.0)
        if c.key not in self.infected:
            return 1e5 + self.tiebreak(c)
        idx = self.infected_order.index(c.key) if c.key in self.infected_order else 0
        return float(idx) * 100.0 + self.tiebreak(c) * 0.01

    def ranking(self) -> list[str]:
        alive = sorted(self.sim.alive(), key=self.score, reverse=True)
        dead = sorted((c for c in self.sim.contestants if not c.alive), key=lambda c: c.eliminated_at or 0, reverse=True)
        return [c.key for c in alive] + [c.key for c in dead]

    def target(self, c):
        alive = self.sim.alive()
        x, y = c.pos
        if c.key in self.infected:
            clean = [o for o in alive if o.key not in self.infected]
            if clean:
                return min(clean, key=lambda o: math.hypot(o.pos[0] - x, o.pos[1] - y)).pos
            return super().target(c)
        zombies = [o for o in alive if o.key in self.infected]
        if zombies:
            nz = min(zombies, key=lambda o: math.hypot(o.pos[0] - x, o.pos[1] - y))
            dx, dy = x - nz.pos[0], y - nz.pos[1]
            d = math.hypot(dx, dy) or 1.0
            # Flee with slight tangential juke so survivors circle pillars instead of pinning themselves in corners
            tx = x + (dx / d * 150.0 - dy / d * 55.0)
            ty = y + (dy / d * 150.0 + dx / d * 55.0)
            lim = getattr(self.sim.arena, "spawn_r", 270.0) * max(0.5, self.sim.edge_k)
            r = math.hypot(tx, ty)
            if r > lim:
                tx, ty = tx * lim / r, ty * lim / r
            return tx, ty
        return super().target(c)

    def zone_state(self):
        alive = self.sim.alive()
        clean_n = sum(1 for c in alive if c.key not in self.infected)
        return {
            "infected": sorted(self.infected),
            "survivors": clean_n,
            "zombie_total": len(alive),
        }


class HoldTheCrown(Goal):
    """v7 Hold the Crown (Keep-Away): one gleaming crown spawns at center. All 9 rivals hunt the Crown Holder;
    bumping the holder steals the crown. First hero to accumulate 7.0 s wearing the crown wins!"""
    key = "hold_the_crown"

    def __init__(self, sim):
        super().__init__(sim)
        self.holder: str | None = None
        self.crown_pos: tuple[float, float] = (0.0, 0.0)
        self.steal_cd: float = 0.0
        self.need: float = 7.0
        self.limit: float = 22.0

    def check(self, t: float) -> None:
        alive = self.sim.alive()
        if not alive:
            return
        self.steal_cd = max(0.0, self.steal_cd - 1.0 / 30.0)

        # If holder fell off the arena, drop crown back to center
        if self.holder is not None and not self.sim.by_key[self.holder].alive:
            self.holder = None
            self.crown_pos = (0.0, 0.0)
            self.sim.event("crown_drop", [], self.crown_pos)

        # Pick up loose crown
        if self.holder is None:
            cx, cy = self.crown_pos
            for c in alive:
                if math.hypot(c.pos[0] - cx, c.pos[1] - cy) <= c.radius + 30.0:
                    self.holder = c.key
                    self.steal_cd = 0.45
                    self.sim.event("crown_grab", [c.key], c.pos, hero=c.is_hero)
                    break
            return

        h = self.sim.by_key[self.holder]
        self.crown_pos = h.pos
        h.score += 1.0 / 30.0
        # Slight golden-crown weight drag so chasers can catch up and force dramatic steals!
        v = h.body.velocity
        self.sim.push(h, -v.x * h.body.mass * 0.45, -v.y * h.body.mass * 0.45)

        if h.score >= self.need:
            self.declare(h.key, t, "crown")
            return

        # Contact steal check
        if self.steal_cd <= 0.0:
            hx, hy = h.pos
            for o in alive:
                if o is h:
                    continue
                if math.hypot(o.pos[0] - hx, o.pos[1] - hy) <= h.radius + o.radius + 9.0:
                    prev_k = h.key
                    self.holder = o.key
                    self.steal_cd = 0.50
                    dx, dy = hx - o.pos[0], hy - o.pos[1]
                    d = math.hypot(dx, dy) or 1.0
                    h.body.apply_impulse_at_world_point((dx / d * 220.0 * h.body.mass, dy / d * 220.0 * h.body.mass), h.body.position)
                    self.sim.event("crown_steal", [o.key, prev_k], o.pos, hero=o.is_hero, by_hero=h.is_hero)
                    break

        if t >= self.limit:
            best = max(alive, key=self.score)
            self.declare(best.key, t, "crown")

    def score(self, c):
        return c.score * 10000.0 + self.tiebreak(c)

    def target(self, c):
        x, y = c.pos
        if self.holder is None:
            return self.crown_pos
        if c.key == self.holder:
            # Crown holder jukes away from the nearest chaser while staying inside the colosseum
            chasers = [o for o in self.sim.alive() if o is not c]
            if chasers:
                nc = min(chasers, key=lambda o: math.hypot(o.pos[0] - x, o.pos[1] - y))
                dx, dy = x - nc.pos[0], y - nc.pos[1]
                d = math.hypot(dx, dy) or 1.0
                tx = x + (dx / d * 165.0 - dy / d * 70.0)
                ty = y + (dy / d * 165.0 + dx / d * 70.0)
                lim = getattr(self.sim.arena, "spawn_r", 275.0) * max(0.5, self.sim.edge_k)
                r = math.hypot(tx, ty)
                if r > lim:
                    tx, ty = tx * lim / r, ty * lim / r
                return tx, ty
            return super().target(c)
        return self.sim.by_key[self.holder].pos

    def zone_state(self):
        return {
            "crown_holder": self.holder,
            "crown_pos": self.crown_pos,
            "crown_need": self.need,
            "scores": {c.key: round(c.score, 2) for c in self.sim.contestants if c.score},
        }


GOAL_CLASSES = {g.key: g for g in (ReachFinish, LastOneStanding, SurviveTimer, CollectItems, HoldAZone, PushOthersOut,
                                    HotPotatoBomb, KingOfTheRingGoal, ZombieInfection, HoldTheCrown)}


def make(sim: "Sim") -> Goal:
    return GOAL_CLASSES[sim.recipe.goal](sim)
