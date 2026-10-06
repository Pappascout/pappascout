"""The short report as one HTML file (Story 5.1, phase 1 prototype).

The vocabulary is Finnish, as all report content is (AD-11's boundary);
everything else here is English. The place marks are the long report's own
words (:data:`~pappascout.render.view.ROUTE_COARSE_MARK` and the rest), so a
reader of both meets one vocabulary.

The picture is the map's guide image -- the one ``callouts.toml``'s splits
are drawn on, projected with the same fit
(:meth:`~pappascout.domain.models.CellSplit.pixel`) -- with every living
player as a dot: CT blue, T red. A map with two floors drawn apart (Nuke)
has one split per floor, and a position is drawn with the fit of the floor
its height is on (:attr:`~pappascout.domain.models.CellSplit.floor_band`).
"""

from __future__ import annotations

import base64
import html
import io
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw

from pappascout.constants import SITE_AREAS
from pappascout.domain.aggregate import _route_place, _uncertain_callouts
from pappascout.domain.models import CellSplit, MapCallouts
from pappascout.domain.report import Report
from pappascout.domain.short_report import (
    PICTURE_BEFORE_DEATH_SECONDS,
    PICTURE_SECONDS,
    SHORT_ROUND_TYPES,
    ShortRound,
)
from pappascout.render.view import (
    GRENADE_ORDER,
    GRENADE_TYPE_FI,
    MATCH_DATE_MISSING,
    ROUTE_COARSE_MARK,
    ROUTE_DIED,
    ROUTE_INFERRED_MARK,
    ROUTE_NO_CALLOUT_MARK,
)
from pappascout.constants import seconds_label

__all__ = ["render_short_report", "map_floors"]

#: The picture's width in pixels: wide enough to read on a phone, small
#: enough that seventy pictures stay a few megabytes.
PICTURE_WIDTH = 480
#: A dot's radius at :data:`PICTURE_WIDTH` -- larger than the long report's
#: point cloud, as he asked.
DOT_RADIUS = 6
DOT_COLOUR: dict[str, str] = {"CT": "#3b82f6", "T": "#ef4444"}
ARROW = "→"

TITLE_FI = "{team} ANALYYSI"
PLAYED_MAPS_FI = "PELATUT KARTAT"
SIDE_FI: dict[str, str] = {"T": "T SIDE", "CT": "CT SIDE"}
BLOCK_FI: dict[str, str] = {
    "pistol": "PISTOOLI",
    "force": "FORCE TAKUT",
    "eco": "ECO TAKUT",
    "full": "DEFAULT",
}
BLOCK_EMPTY_FI = "ei kierroksia"
OUTCOME_FI: dict[bool | None, str] = {
    True: "voitto",
    False: "häviö",
    None: "tulos ei tiedossa",
}
VERSUS_FI = "vs"
ROUND_FI = "kierros {round_no}"
SITE_FI = "{site}-sitelle {seconds} s"
SITE_PLAYERS_FI = "({players})"
NO_SITE_FI = "ei sitellä {seconds} s mennessä"
NO_ROUTE_FI = "{players} ilman reittiä"
PICTURE_FI = "Kuva {seconds} s"
PICTURE_DEATH_FI = " (ensimmäinen kuolema {seconds} s)"
PICTURE_FIRST_SAMPLE_FI = ", ensimmäinen näytepiste"
PICTURE_AFTER_DEATH_FI = " -- kuva on ensimmäisen kuoleman jälkeen"
NO_PICTURE_FI = "Ei kuvaa: {reason}"
NO_IMAGE_FI = "kartalle ei ole karttakuvaa"
NO_SAMPLE_FI = "kierroksella ei ole näytepistettä"
LEGEND_FI = (
    "Punainen piste = T-pelaaja, sininen = CT-pelaaja, elossa kuvan "
    "hetkellä. Kuvan hetki on {picture} s freezetimen jälkeen tai "
    "{before} s ennen kierroksen ensimmäistä kuolemaa, jos se on aiemmin; "
    "sijainnit ovat 3 sekunnin näytepisteistä, joten kuva on viimeisin "
    "näytepiste ennen sitä hetkeä. Rivi: mille sitelle joukkue ensimmäisenä "
    "astui ja milloin (suluissa montako pelaajaa sitellä kävi), sitten "
    "pelaajat ryhmiteltyinä: ensimmäinen risteys {arrow} viimeinen risteys "
    "ennen siteä {arrow} site, tai jos pelaaja ei käynyt sitellä, "
    "ensimmäinen risteys {arrow} viimeinen paikka jossa hänet nähtiin "
    "elossa. Reitit on luettu näytepisteistä 6-45 s. Utility: joukkueen "
    "omat savut, valot ja poltot heittojärjestyksessä 45 s asti, nimettynä "
    "räjähdyspaikan mukaan. Räjähdyspaikka on aina arvio: se on demon "
    "havaituista pelaajasijainneista lähin."
)


def map_floors(callouts: MapCallouts | None) -> list[CellSplit]:
    """A map's guide-image floors: one split per distinct fit and floor."""
    floors: dict[tuple, CellSplit] = {}
    for entry in (callouts or {}).values():
        split = entry.split
        if split is not None:
            floors.setdefault(
                (split.image, split.fit, split.zmin, split.zmax), split
            )
    return list(floors.values())


def _floor_for(floors: Sequence[CellSplit], z: float) -> CellSplit | None:
    for split in floors:
        low, high = split.floor_band
        if low <= z < high:
            return split
    return None


@lru_cache(maxsize=8)
def _base_image(path: Path) -> Image.Image:
    image = Image.open(path).convert("RGB")
    scale = PICTURE_WIDTH / image.width
    return image.resize((PICTURE_WIDTH, round(image.height * scale)))


def _picture(
    short: ShortRound, floors: Sequence[CellSplit], image_dir: Path
) -> str | None:
    """The round's picture as a data URI, or ``None`` without an image."""
    if not floors or short.moment_seconds is None:
        return None
    path = image_dir / floors[0].image
    if not path.is_file():
        return None
    original_width = Image.open(path).width
    scale = PICTURE_WIDTH / original_width
    image = _base_image(path).copy()
    draw = ImageDraw.Draw(image)
    for dot in short.dots:
        split = _floor_for(floors, dot.z)
        if split is None:
            continue
        px, py = split.pixel(dot.x, dot.y)
        x, y = px * scale, py * scale
        draw.ellipse(
            (x - DOT_RADIUS, y - DOT_RADIUS, x + DOT_RADIUS, y + DOT_RADIUS),
            fill=DOT_COLOUR.get(dot.side, "#ffffff"),
            outline="#ffffff",
            width=2,
        )
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=72)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _place(place: tuple[str | None, str | None] | None, extra: Sequence[str] = ()) -> str:
    """A place with the long report's marks (``outside (karkea, arvio)``)."""
    label, flag = place if place is not None else (None, None)
    marks: list[str] = []
    if flag in ("coarse", "coarse_inferred"):
        marks.append(ROUTE_COARSE_MARK.strip(" ()"))
    if flag in ("inferred", "coarse_inferred"):
        marks.append(ROUTE_INFERRED_MARK.strip(" ()"))
    if flag == "no_callout":
        marks.append(ROUTE_NO_CALLOUT_MARK.strip(" ()"))
    marks.extend(extra)
    text = html.escape(label or "?")
    return f"{text} ({', '.join(marks)})" if marks else text


def _seconds(value: float) -> str:
    return seconds_label(round(value, 1))


def _line(short: ShortRound, side: str, site_label: Mapping[str, str]) -> str:
    """The one line: sites, groups, utility. A part with no data is left out."""
    parts: list[str] = []
    if side == "T":
        if short.sites:
            parts.append(
                ", ".join(
                    SITE_FI.format(site=s.site, seconds=_seconds(s.seconds))
                    + " "
                    + SITE_PLAYERS_FI.format(players=s.players)
                    for s in short.sites
                )
            )
        elif short.last_sample_seconds is not None:
            parts.append(
                NO_SITE_FI.format(seconds=_seconds(short.last_sample_seconds))
            )
    groups = []
    for group in short.groups:
        chain = [_place(group.start)] if group.start else []
        if group.via:
            chain.append(_place(group.via))
        if group.site:
            chain.append(html.escape(site_label[group.site]))
        elif group.end:
            chain.append(
                (ROUTE_DIED + " " if group.died else "") + _place(group.end)
            )
        groups.append(f"{group.players} " + f" {ARROW} ".join(chain))
    if short.players_without_route:
        groups.append(NO_ROUTE_FI.format(players=short.players_without_route))
    if groups:
        parts.append(", ".join(groups))
    by_type: dict[str, list[str]] = {}
    for grenade in short.grenades:
        # Every detonation's place is an estimate (``EVENTS.area_source``);
        # the legend says so once instead of on every grenade.
        text = _place(grenade.place)
        if grenade.count > 1:
            text += f" ×{grenade.count}"
        by_type.setdefault(grenade.grenade_type, []).append(text)
    for gtype in sorted(by_type, key=GRENADE_ORDER.index):
        parts.append(f"{GRENADE_TYPE_FI[gtype]} " + ", ".join(by_type[gtype]))
    return " · ".join(parts)


def _caption(short: ShortRound) -> str:
    """When the picture is, and why, said plainly (the module's rule)."""
    if short.moment_seconds is None:
        return NO_PICTURE_FI.format(reason=NO_SAMPLE_FI)
    text = PICTURE_FI.format(seconds=_seconds(short.moment_seconds))
    death = short.first_death_seconds
    if short.moment_after_asked:
        text += PICTURE_FIRST_SAMPLE_FI
    if death is not None and (
        short.moment_after_asked or short.asked_seconds < PICTURE_SECONDS
    ):
        text += PICTURE_DEATH_FI.format(seconds=_seconds(death))
        if short.moment_seconds >= death:
            text += PICTURE_AFTER_DEATH_FI
    return text


def _map_title(map_name: str) -> str:
    return map_name.removeprefix("de_").capitalize()


_CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;
background:#f6f7f9;color:#16181d;line-height:1.45}
main{max-width:720px;margin:0 auto;padding:16px}
h1{font-size:1.5rem;margin:.5rem 0 1rem}
h2{font-size:1.25rem;margin:0}
h3{font-size:1.05rem;margin:1.2rem 0 .3rem;letter-spacing:.04em}
h4{font-size:.9rem;margin:1rem 0 .4rem;color:#4b5563;letter-spacing:.05em}
details{background:#fff;border:1px solid #e3e6ea;border-radius:10px;
padding:12px 14px;margin:0 0 14px}
summary{cursor:pointer}
ul.maps{list-style:none;padding:0;margin:0 0 1rem}
ul.maps li{font-weight:600}
.round{margin:0 0 14px}
.meta{font-size:.85rem;color:#6b7280}
.line{margin:.15rem 0 .35rem}
img{display:block;width:100%;max-width:480px;height:auto;border-radius:6px}
.cap{font-size:.8rem;color:#6b7280;margin-top:.2rem}
.legend{font-size:.85rem;color:#4b5563}
.empty{color:#9ca3af;font-size:.9rem}
"""


def render_short_report(
    report: Report,
    blocks: Mapping[str, Mapping[tuple[str, str], Sequence[ShortRound]]],
    callouts: Mapping[str, MapCallouts],
    image_dir: Path,
) -> str:
    """The whole short report as one self-contained HTML document."""
    team = html.escape(report.team.display_name)
    out = [
        "<!doctype html><html lang='fi'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>{team} -- analyysi</title><style>{_CSS}</style></head>",
        f"<body><main><h1>{TITLE_FI.format(team=team.upper())}</h1>",
        f"<h4>{PLAYED_MAPS_FI}</h4><ul class='maps'>",
    ]
    maps = sorted(report.maps, key=lambda m: -len(m.played_maps))
    for map_report in maps:
        out.append(
            f"<li>{_map_title(map_report.map_name).upper()} "
            f"{len(map_report.played_maps)}</li>"
        )
    out.append("</ul>")
    out.append(
        "<p class='legend'>"
        + html.escape(
            LEGEND_FI.format(
                picture=_seconds(PICTURE_SECONDS),
                before=_seconds(PICTURE_BEFORE_DEATH_SECONDS),
                arrow=ARROW,
            )
        )
        + "</p>"
    )
    for map_report in maps:
        map_callouts = callouts.get(map_report.map_name)
        floors = map_floors(map_callouts)
        uncertain = _uncertain_callouts(map_callouts)
        site_label = {
            site: _route_place(area, map_callouts, uncertain).label or site
            for site, area in SITE_AREAS.items()
        }
        played = {p.map_demo_id: p for p in map_report.played_maps}
        out.append(
            f"<details open><summary><h2 style='display:inline'>"
            f"{_map_title(map_report.map_name)}</h2></summary>"
        )
        map_blocks = blocks.get(map_report.map_name, {})
        for side in ("T", "CT"):
            out.append(f"<h3>{SIDE_FI[side]}</h3>")
            for round_type in SHORT_ROUND_TYPES:
                out.append(f"<h4>{BLOCK_FI[round_type]}</h4>")
                rounds = map_blocks.get((side, round_type), [])
                if not rounds:
                    out.append(f"<p class='empty'>{BLOCK_EMPTY_FI}</p>")
                    continue
                for short in rounds:
                    entry = played.get(short.map_demo_id)
                    date = (
                        entry.played_on.strftime("%d.%m.%Y")
                        if entry and entry.played_on
                        else MATCH_DATE_MISSING
                    )
                    meta = [
                        date,
                        *(
                            [f"{VERSUS_FI} {html.escape(entry.opponent)}"]
                            if entry and entry.opponent
                            else []
                        ),
                        ROUND_FI.format(round_no=short.round_no),
                        OUTCOME_FI[short.won],
                    ]
                    out.append("<div class='round'>")
                    out.append(f"<div class='meta'>{' · '.join(meta)}</div>")
                    line = _line(short, side, site_label)
                    if line:
                        out.append(f"<div class='line'>{line}</div>")
                    picture = _picture(short, floors, image_dir)
                    if picture is not None:
                        out.append(f"<img src='{picture}' alt='' loading='lazy'>")
                        out.append(f"<div class='cap'>{_caption(short)}</div>")
                    else:
                        reason = (
                            NO_SAMPLE_FI
                            if short.moment_seconds is None
                            else NO_IMAGE_FI
                        )
                        out.append(
                            f"<div class='cap'>{NO_PICTURE_FI.format(reason=reason)}</div>"
                        )
                    out.append("</div>")
        out.append("</details>")
    out.append("</main></body></html>")
    return "\n".join(out)
