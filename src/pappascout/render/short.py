"""The short report as one HTML file (Story 5.1).

**Computes nothing**, as the rest of ``render``: every round, every line
part, every position and every rule the legend states comes from
``report.json`` (:attr:`~pappascout.domain.report.MapReport.short_rounds`,
:attr:`~pappascout.domain.report.Report.short_report`), the maps in the order
``aggregate`` gave them, and the guide images come in as bytes from the stage
-- this module opens no file.

The vocabulary is Finnish, as all report content is (AD-11's boundary);
everything else here is English. A place is written by the long report's own
function (:func:`~pappascout.render.view._route_place_label`) with an HTML
escape instead of its Markdown one, so a reader of both reports meets one
vocabulary and one set of marks.

The picture is the map's guide image (:attr:`~pappascout.domain.report
.MapReport.picture`) with the positions projected by each floor's fit
(:meth:`~pappascout.domain.report.PictureFit.pixel`), each position by the
floor its height is on (Nuke draws its lower floor apart). Smokes and fires
are drawn first, then the living players as dots and the dead as crosses,
each in its side's colour: CT blue, T red.
"""

from __future__ import annotations

import base64
import html
import io
from collections.abc import Mapping

from PIL import Image, ImageDraw, UnidentifiedImageError

from pappascout.constants import seconds_label
from pappascout.domain.report import (
    MapPicture,
    MapReport,
    PlayedMap,
    Report,
    RoutePlace,
    ShortPosition,
    ShortReportRules,
    ShortRound,
)
from pappascout.render.view import (
    MATCH_DATE_MISSING,
    ROUTE_DIED,
    UNKNOWN_AREA,
    _Flags,
    _grenade,
    _route_place_label,
)

__all__ = ["render_short_report", "image_problem"]

#: The picture's width in pixels (his answer of 2026-10-14: the size is ok).
PICTURE_WIDTH = 480
#: A living player's dot radius -- larger than the long report's point
#: cloud, as he asked.
DOT_RADIUS = 6
#: Half the length of a dead player's cross.
CROSS_RADIUS = 6
#: A smoke and a fire, as symbols and not to scale.
SMOKE_RADIUS = 13
FIRE_RADIUS = 6
SIDE_COLOUR: dict[str, tuple[int, int, int]] = {
    "CT": (59, 130, 246),
    "T": (239, 68, 68),
}
SMOKE_FILL = (220, 220, 220, 120)
FIRE_FILL = (249, 115, 22, 200)
ARROW = "→"
#: An undated demo's label is its id, shortened past this many characters
#: to its head and tail -- the tail keeps a best-of's ``-0`` / ``-1`` apart.
DEMO_LABEL_MAX = 24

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
BLOCKS_EMPTY_FI = "Ei kierroksia: {blocks}"
OUTCOME_FI: dict[bool | None, str] = {
    True: "voitto",
    False: "häviö",
    None: "tulos ei tiedossa",
}
VERSUS_FI = "vs"
ROUND_FI = "kierros {round_no}"
DEMO_FI = "demo {label}"
SITE_FI = "{site}-sitelle {seconds} s: {ways}"
SITE_DIED_FI = " ({died} kuoli)"
DIRECT_FI = "suoraan"
NO_SITE_FI = "ei sitellä {seconds} s mennessä"
NO_ROUTE_FI = "{players} ilman reittiä"
SETUP_FI = "asetelma {seconds} s: {spots}"
ROTATION_FI = "kierto {players} {from_site} {arrow} {to_site} ({seconds} s)"
PICTURE_FI = "Kuva {seconds} s"
PICTURE_DEATH_FI = " (ensimmäinen kuolema {seconds} s)"
PICTURE_FIRST_SAMPLE_FI = ", ensimmäinen näytepiste"
PICTURE_AFTER_DEATH_FI = " -- kuva on ensimmäisen kuoleman jälkeen"
PICTURE_PLAYERS_FI = " · {sampled}/{players} pelaajaa näkyvissä"
NO_PICTURE_FI = "Ei kuvaa: {reason}"
NO_PICTURES_FI = "Ei kuvia: {reason}"
NO_IMAGE_FI = "kartalle ei ole karttakuvaa"
IMAGE_MISSING_FI = "karttakuvaa ei voitu lukea arkistosta"
NO_SAMPLE_FI = "kierroksella ei ole näytepistettä"
LEGEND_FI = (
    "Kuva: piste = elossa, risti = kuollut kuolinpaikallaan; punainen T, "
    "sininen CT. Harmaa ympyrä = savu (heitetty ennen kuvan hetkeä, "
    "piirretty paikkaan johon se jäi; voi olla vielä ilmassa), oranssi = "
    "molotov tai poltto (syttynyt alle {fire} s ennen; ilmassa räjähtäneet, "
    "{airburst} s tai myöhemmin heitosta, jätetty pois); reunan väri = "
    "heittäjän puoli. Kuvan hetki: {picture} s freezetimen jälkeen tai "
    "{before} s ennen ensimmäistä kuolemaa, viimeisin näytepiste siihen "
    "mennessä{interval}. T: sitelle menneet sisääntulon mukaan (suoraan = ei "
    "risteystä aloituksen jälkeen), muut ensimmäinen risteys {arrow} "
    "viimeinen paikka. CT: asetelma kuvan hetkellä sitejen mukaan, sitten "
    "kierrot. Reitit ja utility {last} s asti; utility = omat savut, "
    "molotovit ja poltot, paikka aina arvio."
)
LEGEND_INTERVAL_FI = " ({seconds} sekunnin välein)"
LEGEND_UNDATED_FI = (
    " Demot, joilla ei ole päivämäärää (ei otteluindeksissä), on järjestetty "
    "demon nimen mukaan eikä päivämäärän."
)


def image_problem(data: bytes) -> str | None:
    """Why a guide image cannot be drawn on, or ``None`` when it can: the
    stage asks before it hands the bytes in, so a broken file costs the map
    its pictures and not the run (the lead's decision B9)."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        return str(exc) or type(exc).__name__
    return None


def _escape(name: str | None) -> str:
    return html.escape(name) if name else UNKNOWN_AREA


def _place(place: RoutePlace) -> str:
    """A place as the long report writes it, escaped for HTML."""
    return _route_place_label(
        place.area,
        place.flag,
        place.alternates_with,
        place.alternates_flag,
        _Flags(),
        escape=_escape,
    )


def _seconds(value: float) -> str:
    return seconds_label(round(value, 1))


def _death_seconds(short: ShortRound, rules: ShortReportRules) -> str:
    """The first death's moment, rounded only as far as it keeps the
    caption's two comparisons true: whether the picture is after the death,
    and whether it is the before-death margin before it."""
    death = short.first_death_seconds
    moment = short.moment_seconds
    assert death is not None and moment is not None
    for digits in (1, 2, 3):
        shown = round(death, digits)
        if (moment >= shown) == (moment >= death) and (
            moment <= shown - rules.before_death_seconds
        ) == (moment <= death - rules.before_death_seconds):
            return seconds_label(shown)
    return seconds_label(death)


def _t_line(short: ShortRound) -> list[str]:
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
                + (SITE_DIED_FI.format(died=site.died) if site.died else "")
                for site in short.sites
            )
        )
    elif short.last_sample_seconds is not None:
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
    return parts


def _ct_line(short: ShortRound) -> list[str]:
    if not short.setup or short.moment_seconds is None:
        return []
    spots: list[str] = []
    for site in ("A", "B", None):
        here = [
            f"{spot.players} {_place(spot.place)}"
            for spot in short.setup
            if spot.site == site
        ]
        if here:
            spots.append((f"{site} " if site else "") + ", ".join(here))
    parts = [
        SETUP_FI.format(
            seconds=_seconds(short.moment_seconds), spots=" · ".join(spots)
        )
    ]
    parts.extend(
        ROTATION_FI.format(
            players=rotation.players,
            from_site=rotation.from_site,
            to_site=rotation.to_site,
            arrow=ARROW,
            seconds=_seconds(rotation.seconds),
        )
        for rotation in short.rotations
    )
    return parts


def _line(short: ShortRound) -> str:
    """The one line. A part with no data is left out."""
    parts = _t_line(short) if short.side == "T" else _ct_line(short)
    by_type: dict[str, list[str]] = {}
    for use in short.utility:
        text = _place(use.place) + (f" ×{use.count}" if use.count > 1 else "")
        by_type.setdefault(use.grenade_type, []).append(text)
    parts.extend(f"{_grenade(g)} " + ", ".join(t) for g, t in by_type.items())
    return " · ".join(parts)


def _caption(short: ShortRound, rules: ShortReportRules) -> str:
    """When the picture is, and why, said plainly (a round with a picture
    has a moment)."""
    moment = short.moment_seconds
    assert moment is not None
    text = PICTURE_FI.format(seconds=_seconds(moment))
    if short.moment_after_asked:
        text += PICTURE_FIRST_SAMPLE_FI
    death = short.first_death_seconds
    if death is not None and (
        short.moment_after_asked or short.asked_seconds < rules.picture_seconds
    ):
        text += PICTURE_DEATH_FI.format(seconds=_death_seconds(short, rules))
        if moment >= death:
            text += PICTURE_AFTER_DEATH_FI
    if short.players_sampled < short.players_in_round:
        text += PICTURE_PLAYERS_FI.format(
            sampled=short.players_sampled, players=short.players_in_round
        )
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


def _demo_label(map_demo_id: str) -> str:
    if len(map_demo_id) <= DEMO_LABEL_MAX:
        return map_demo_id
    half = (DEMO_LABEL_MAX - 1) // 2
    return f"{map_demo_id[:half]}…{map_demo_id[-half:]}"


_CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;
background:#f6f7f9;color:#16181d;line-height:1.45}
main{max-width:720px;margin:0 auto;padding:16px}
h1,h2,h3,h4,summary,.line,.meta{overflow-wrap:anywhere}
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
    """The round's header line: date (or the demo, undated), opponent,
    round, outcome. The opponent is **stated** on the round's own row,
    looked up by its demo -- never grouped or sorted by (Story 4.10,
    ``tests/test_layering.py``)."""
    if entry is not None and entry.played_on is not None:
        when = entry.played_on.strftime("%d.%m.%Y")
    elif entry is not None:
        when = DEMO_FI.format(label=html.escape(_demo_label(short.map_demo_id)))
    else:
        when = MATCH_DATE_MISSING
    meta = [
        when,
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
    rules: ShortReportRules,
) -> list[str]:
    out = [
        "<div class='round'>",
        f"<div class='meta'>{_round_meta(short, entry)}</div>",
    ]
    line = _line(short)
    if line:
        out.append(f"<div class='line'>{line}</div>")
    if short.moment_seconds is None:
        out.append(f"<div class='cap'>{NO_PICTURE_FI.format(reason=NO_SAMPLE_FI)}</div>")
    elif picture is not None and base is not None:
        out.append(f"<img src='{_picture(short, picture, base)}' alt=''>")
        out.append(f"<div class='cap'>{_caption(short, rules)}</div>")
    out.append("</div>")
    return out


def _map_section(
    map_report: MapReport, images: Mapping[str, bytes], rules: ShortReportRules
) -> list[str]:
    picture = map_report.picture
    data = images.get(picture.image) if picture is not None else None
    base = _base_image(data) if data is not None else None
    played = {p.map_demo_id: p for p in map_report.played_maps}
    out = [
        "<details open><summary><h2 style='display:inline'>"
        f"{html.escape(_map_title(map_report.map_name))}</h2></summary>"
    ]
    if base is None:
        reason = NO_IMAGE_FI if picture is None else IMAGE_MISSING_FI
        out.append(f"<p class='empty'>{NO_PICTURES_FI.format(reason=reason)}</p>")
    rounds = map_report.short_rounds or []
    for side in ("T", "CT"):
        out.append(f"<h3>{SIDE_FI[side]}</h3>")
        empty = []
        for round_type in rules.round_types:
            block = [
                r for r in rounds if r.side == side and r.round_type == round_type
            ]
            if not block:
                empty.append(BLOCK_FI[round_type])
                continue
            out.append(f"<h4>{BLOCK_FI[round_type]}</h4>")
            for short in block:
                out.extend(
                    _round(short, played.get(short.map_demo_id), picture, base, rules)
                )
        if empty:
            out.append(
                f"<p class='empty'>{BLOCKS_EMPTY_FI.format(blocks=', '.join(empty))}</p>"
            )
    out.append("</details>")
    return out


def _legend(rules: ShortReportRules, undated: bool) -> str:
    grid = rules.sample_seconds
    text = LEGEND_FI.format(
        fire=_seconds(rules.fire_burn_seconds),
        airburst=_seconds(rules.fire_airburst_seconds),
        picture=_seconds(rules.picture_seconds),
        before=_seconds(rules.before_death_seconds),
        interval=(
            LEGEND_INTERVAL_FI.format(seconds=_seconds(rules.sample_interval_seconds))
            if rules.sample_interval_seconds is not None
            else ""
        ),
        arrow=ARROW,
        last=_seconds(grid[-1]) if grid else "?",
    )
    return text + (LEGEND_UNDATED_FI if undated else "")


def render_short_report(report: Report, images: Mapping[str, bytes]) -> str | None:
    """The short report as one self-contained HTML document, or ``None``
    when the report was built without one (:attr:`Report.short_report`).

    Args:
        report: The validated report. Its maps are written in its order.
        images: Guide image name -> its bytes, each one the stage found
            readable (:func:`image_problem`). A map whose image is not here
            says so once.
    """
    rules = report.short_report
    if rules is None:
        return None
    team = html.escape(report.team.display_name.upper())
    undated = any(
        entry.played_on is None
        for m in report.maps
        for entry in m.played_maps
        if any(r.map_demo_id == entry.map_demo_id for r in m.short_rounds or [])
    )
    out = [
        "<!doctype html><html lang='fi'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>{TITLE_FI.format(team=team)}</title><style>{_CSS}</style></head>",
        f"<body><main><h1>{TITLE_FI.format(team=team)}</h1>",
        f"<h4>{PLAYED_MAPS_FI}</h4><ul class='maps'>",
        *(
            f"<li>{html.escape(_map_title(m.map_name).upper())} "
            f"{len(m.played_maps)}</li>"
            for m in report.maps
        ),
        "</ul>",
        f"<p class='legend'>{html.escape(_legend(rules, undated))}</p>",
    ]
    for map_report in report.maps:
        out.extend(_map_section(map_report, images, rules))
    out.append("</main></body></html>")
    return "\n".join(out) + "\n"

