"""The short report as one HTML file (Story 5.1).

**Computes nothing**, as the rest of ``render``: every round, every line
part and every position comes from ``report.json``
(:attr:`~pappascout.domain.report.MapReport.short_rounds`), and the guide
images come in as bytes from the stage -- this module opens no file.

The vocabulary is Finnish, as all report content is (AD-11's boundary);
everything else here is English. The place marks are the long report's own
words (:data:`~pappascout.render.view.ROUTE_COARSE_MARK` and the rest), so a
reader of both meets one vocabulary.

The picture is the map's guide image (:attr:`~pappascout.domain.report
.MapReport.picture`) with the positions projected by the splits' fit
(:meth:`~pappascout.domain.models.GuideFit.pixel`), each with the fit of the
floor its height is on (Nuke draws its lower floor apart). Burning smokes and
fires are drawn first, then the living players as dots and the dead as
crosses, each in its side's colour: CT blue, T red.
"""

from __future__ import annotations

import base64
import html
import io
from collections.abc import Mapping

from PIL import Image, ImageDraw

from pappascout.constants import seconds_label
from pappascout.domain.report import (
    MapPicture,
    MapReport,
    PlayedMap,
    Report,
    RoutePlace,
    ShortPosition,
    ShortRound,
)
from pappascout.domain.short_report import (
    FIRE_BURN_SECONDS,
    PICTURE_BEFORE_DEATH_SECONDS,
    PICTURE_SECONDS,
    SHORT_ROUND_TYPES,
)
from pappascout.render.view import (
    GRENADE_ORDER,
    GRENADE_TYPE_FI,
    MATCH_DATE_MISSING,
    ROUTE_COARSE_MARK,
    ROUTE_DIED,
    ROUTE_INFERRED_MARK,
    ROUTE_NO_CALLOUT_MARK,
    ROUTE_RETURN,
)

__all__ = ["render_short_report"]

#: The picture's width in pixels (his answer of 2026-10-14: the size is ok).
PICTURE_WIDTH = 480
#: A living player's dot radius -- larger than the long report's point
#: cloud, as he asked.
DOT_RADIUS = 6
#: Half the length of a dead player's cross.
CROSS_RADIUS = 6
#: A burning smoke and a fire, as symbols and not to scale.
SMOKE_RADIUS = 13
FIRE_RADIUS = 6
SIDE_COLOUR: dict[str, tuple[int, int, int]] = {
    "CT": (59, 130, 246),
    "T": (239, 68, 68),
}
SMOKE_FILL = (220, 220, 220, 120)
FIRE_FILL = (249, 115, 22, 200)
ARROW = "→"

TITLE_FI = "{team} ANALYYSI"
PLAYED_MAPS_FI = "PELATUT KARTAT"
SIDE_FI: dict[str, str] = {"T": "T SIDE", "CT": "CT SIDE"}
BLOCK_FI: dict[str, str] = {
    "pistol": "PISTOOLI",
    "force": "FORCE TAKUT",
    "eco": "ECO TAKUT",
    "half": "PUOLIOSTOT",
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
SITE_FI = "{site}-sitelle {seconds} s: {ways}"
DIRECT_FI = "suoraan"
NO_SITE_FI = "ei sitellä {seconds} s mennessä"
NO_ROUTE_FI = "{players} ilman reittiä"
PICTURE_FI = "Kuva {seconds} s"
PICTURE_DEATH_FI = " (ensimmäinen kuolema {seconds} s)"
PICTURE_FIRST_SAMPLE_FI = ", ensimmäinen näytepiste"
PICTURE_AFTER_DEATH_FI = " -- kuva on ensimmäisen kuoleman jälkeen"
NO_PICTURE_FI = "Ei kuvaa: {reason}"
NO_IMAGE_FI = "kartalle ei ole karttakuvaa"
IMAGE_MISSING_FI = "karttakuvaa ei löytynyt arkistosta"
NO_SAMPLE_FI = "kierroksella ei ole näytepistettä"
LEGEND_FI = (
    "Kuva: piste = elossa, risti = kuollut kuolinpaikallaan; punainen T, "
    "sininen CT. Harmaa ympyrä = savu (heitetty ennen kuvan hetkeä, "
    "piirretty paikkaan johon se jäi; voi olla vielä ilmassa), oranssi = "
    "molotov tai poltto (syttynyt alle {fire} s ennen); reunan väri = "
    "heittäjän puoli. Kuvan hetki: {picture} s freezetimen jälkeen tai "
    "{before} s ennen ensimmäistä kuolemaa, viimeisin 3 sekunnin näytepiste "
    "siihen mennessä. Rivi: sitelle menneet sisääntulon mukaan (suoraan = "
    "ei risteystä aloituksen jälkeen), muut ensimmäinen risteys {arrow} "
    "viimeinen paikka. Utility: omat savut, molotovit ja poltot 45 s asti; "
    "paikka on aina arvio."
)


def _place(place: RoutePlace | None) -> str:
    """A place with the long report's marks (``outside (karkea)``)."""
    if place is None:
        return "?"
    text = _marked(place.area, place.flag)
    if place.alternates_with is not None:
        text += f" {ROUTE_RETURN} " + _marked(
            place.alternates_with, place.alternates_flag
        )
    return text


def _marked(area: str | None, flag: str | None) -> str:
    marks: list[str] = []
    if flag in ("coarse", "coarse_inferred"):
        marks.append(ROUTE_COARSE_MARK.strip(" ()"))
    if flag in ("inferred", "coarse_inferred"):
        marks.append(ROUTE_INFERRED_MARK.strip(" ()"))
    if flag == "no_callout":
        marks.append(ROUTE_NO_CALLOUT_MARK.strip(" ()"))
    text = html.escape(area or "?")
    return f"{text} ({', '.join(marks)})" if marks else text


def _seconds(value: float) -> str:
    return seconds_label(round(value, 1))


def _line(short: ShortRound) -> str:
    """The one line: sites, groups, utility. A part with no data is left out."""
    parts: list[str] = []
    if short.sites:
        parts.append(
            "; ".join(
                SITE_FI.format(
                    site=site.site,
                    seconds=_seconds(site.seconds),
                    ways=", ".join(
                        f"{way.players} "
                        + (DIRECT_FI if way.way_in is None else _place(way.way_in))
                        for way in site.ways
                    ),
                )
                for site in short.sites
            )
        )
    elif short.side == "T" and short.last_sample_seconds is not None:
        parts.append(NO_SITE_FI.format(seconds=_seconds(short.last_sample_seconds)))
    groups = []
    for group in short.groups:
        chain = [_place(group.start)] if group.start else []
        if group.end:
            chain.append((ROUTE_DIED + " " if group.died else "") + _place(group.end))
        groups.append(f"{group.players} " + f" {ARROW} ".join(chain))
    if short.players_without_route:
        groups.append(NO_ROUTE_FI.format(players=short.players_without_route))
    if groups:
        parts.append(", ".join(groups))
    by_type: dict[str, list[str]] = {}
    for use in short.utility:
        text = _place(use.place) + (f" ×{use.count}" if use.count > 1 else "")
        by_type.setdefault(use.grenade_type, []).append(text)
    for gtype in sorted(
        by_type,
        key=lambda g: GRENADE_ORDER.index(g) if g in GRENADE_ORDER else 99,
    ):
        name = GRENADE_TYPE_FI.get(gtype, gtype)
        parts.append(f"{name} " + ", ".join(by_type[gtype]))
    return " · ".join(parts)


def _caption(short: ShortRound) -> str:
    """When the picture is, and why, said plainly."""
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


def _base_image(data: bytes) -> tuple[Image.Image, float]:
    image = Image.open(io.BytesIO(data)).convert("RGBA")
    scale = PICTURE_WIDTH / image.width
    return image.resize((PICTURE_WIDTH, round(image.height * scale))), scale


def _projector(picture: MapPicture, scale: float):
    def project(mark: ShortPosition) -> tuple[float, float] | None:
        for floor in picture.floors:
            if floor.holds(mark.z):
                px, py = floor.fit.pixel(mark.x, mark.y)
                return px * scale, py * scale
        return None

    return project


def _picture(
    short: ShortRound, picture: MapPicture, base: tuple[Image.Image, float]
) -> str:
    """The round's picture as a ``data:`` URI."""
    image, scale = base
    project = _projector(picture, scale)
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for grenade in short.grenades:
        at = project(grenade)
        if at is None:
            continue
        x, y = at
        smoke = grenade.grenade_type == "smoke"
        r = SMOKE_RADIUS if smoke else FIRE_RADIUS
        draw.ellipse(
            (x - r, y - r, x + r, y + r),
            fill=SMOKE_FILL if smoke else FIRE_FILL,
            outline=SIDE_COLOUR[grenade.side] + (255,),
            width=2,
        )
    image = Image.alpha_composite(image, overlay)
    draw = ImageDraw.Draw(image)
    for player in short.alive:
        at = project(player)
        if at is None:
            continue
        x, y = at
        draw.ellipse(
            (x - DOT_RADIUS, y - DOT_RADIUS, x + DOT_RADIUS, y + DOT_RADIUS),
            fill=SIDE_COLOUR[player.side],
            outline=(255, 255, 255),
            width=2,
        )
    for death in short.deaths:
        at = project(death)
        if at is None:
            continue
        x, y = at
        r = CROSS_RADIUS
        for width, colour in ((5, (0, 0, 0)), (3, SIDE_COLOUR[death.side])):
            draw.line((x - r, y - r, x + r, y + r), fill=colour, width=width)
            draw.line((x - r, y + r, x + r, y - r), fill=colour, width=width)
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=72)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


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


def _round_meta(short: ShortRound, entry: PlayedMap | None) -> str:
    """The round's header line: date, opponent, round, outcome. The opponent
    is **stated** on the round's own row, looked up by its demo -- never
    grouped or sorted by (Story 4.10, ``tests/test_layering.py``)."""
    meta = [
        entry.played_on.strftime("%d.%m.%Y")
        if entry is not None and entry.played_on
        else MATCH_DATE_MISSING,
        *(
            [f"{VERSUS_FI} {html.escape(entry.opponent)}"]
            if entry is not None and entry.opponent
            else []
        ),
        ROUND_FI.format(round_no=short.round_no),
        OUTCOME_FI[short.won],
    ]
    return " · ".join(meta)


def _round(
    short: ShortRound,
    entry: PlayedMap | None,
    picture: MapPicture | None,
    base: tuple[Image.Image, float] | None,
) -> list[str]:
    out = [
        "<div class='round'>",
        f"<div class='meta'>{_round_meta(short, entry)}</div>",
    ]
    line = _line(short)
    if line:
        out.append(f"<div class='line'>{line}</div>")
    if short.moment_seconds is None:
        reason: str | None = NO_SAMPLE_FI
    elif picture is None:
        reason = NO_IMAGE_FI
    elif base is None:
        reason = IMAGE_MISSING_FI
    else:
        reason = None
        out.append(f"<img src='{_picture(short, picture, base)}' alt=''>")
        out.append(f"<div class='cap'>{_caption(short)}</div>")
    if reason is not None:
        out.append(f"<div class='cap'>{NO_PICTURE_FI.format(reason=reason)}</div>")
    out.append("</div>")
    return out


def _map_section(map_report: MapReport, images: Mapping[str, bytes]) -> list[str]:
    picture = map_report.picture
    data = images.get(picture.image) if picture is not None else None
    base = _base_image(data) if data is not None else None
    played = {p.map_demo_id: p for p in map_report.played_maps}
    out = [
        "<details open><summary><h2 style='display:inline'>"
        f"{_map_title(map_report.map_name)}</h2></summary>"
    ]
    for side in ("T", "CT"):
        out.append(f"<h3>{SIDE_FI[side]}</h3>")
        for round_type in SHORT_ROUND_TYPES:
            out.append(f"<h4>{BLOCK_FI[round_type]}</h4>")
            rounds = [
                r
                for r in map_report.short_rounds
                if r.side == side and r.round_type == round_type
            ]
            if not rounds:
                out.append(f"<p class='empty'>{BLOCK_EMPTY_FI}</p>")
            for short in rounds:
                out.extend(_round(short, played.get(short.map_demo_id), picture, base))
    out.append("</details>")
    return out


def render_short_report(report: Report, images: Mapping[str, bytes]) -> str | None:
    """The short report as one self-contained HTML document, or ``None``
    when no map carries short rounds (a report built without them).

    Args:
        report: The validated report.
        images: Guide image name -> its bytes, as the stage read them. A map
            whose image is missing says so under each round.
    """
    maps = sorted(
        (m for m in report.maps if m.short_rounds),
        key=lambda m: (-len(m.played_maps), m.map_name),
    )
    if not maps:
        return None
    team = html.escape(report.team.display_name)
    legend = LEGEND_FI.format(
        fire=_seconds(FIRE_BURN_SECONDS),
        picture=_seconds(PICTURE_SECONDS),
        before=_seconds(PICTURE_BEFORE_DEATH_SECONDS),
        arrow=ARROW,
    )
    out = [
        "<!doctype html><html lang='fi'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>{team} -- analyysi</title><style>{_CSS}</style></head>",
        f"<body><main><h1>{TITLE_FI.format(team=team.upper())}</h1>",
        f"<h4>{PLAYED_MAPS_FI}</h4><ul class='maps'>",
        *(
            f"<li>{_map_title(m.map_name).upper()} {len(m.played_maps)}</li>"
            for m in maps
        ),
        "</ul>",
        f"<p class='legend'>{html.escape(legend)}</p>",
    ]
    for map_report in maps:
        out.extend(_map_section(map_report, images))
    out.append("</main></body></html>")
    return "\n".join(out) + "\n"
