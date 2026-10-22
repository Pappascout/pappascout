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
escape instead of its Markdown one, and the arrow, the grenade names, the
date and opponent marks and the block order are the long report's too --
the private ones named as one contract,
:data:`~pappascout.render.view.SHORT_REPORT_VIEW_PARTS`. Seconds are
written by :func:`~pappascout.constants.seconds_label`, the one spelling the
long report's rows use.

The picture is the map's guide image (:attr:`~pappascout.domain.report
.MapReport.picture`) with the positions projected by each floor's fit
(:meth:`~pappascout.domain.report.PictureFit.pixel`), each position by the
floor its height is on (Nuke draws its lower floor apart; the floors cover
every height, :class:`~pappascout.domain.report.MapPicture`). Smokes and
fires are drawn first, then the living players as dots and the dead as
crosses, each in its side's colour: CT blue, T red.

**The replay** (Story 5.2) is each round's
:attr:`~pappascout.domain.report.ShortRound.replay`, projected by the same
fits into whole pixels and embedded once as JSON, with the map's image once
per map and the canvas sized by that map's own image; a small inline script
draws it on a canvas. No library and no file to fetch. The blob escapes
``<``, so a player's name cannot close its script element; the names reach
the page only as canvas text, never as markup. The script decides nothing
the report has not: each step is projected on the floor its track names
(:attr:`~pappascout.domain.report.ReplayTrack.floors`), it snaps where the
floor changes (``jumps``), shows an HE or a flash for the rules'
``burst_seconds``, and states the rules' observed track step and dwell.

How a track is drawn between its steps: a straight line between two seen
steps, a snap at a marked floor change, **the nearer seen step across a
gap** (a step with no row), nothing before the first seen step, and
**nothing after the last one**, so a player is never drawn alive past his
death -- his dot goes at his last step seen alive, up to one step before
his cross appears. The last step is the round's end tick, at the round's
end and not on the step grid, and the slider reaches it. A smoke or fire
clipped at the round's end is still drawn on that last frame, and a dot
outside the picture is drawn at its edge (Dust2's guide image cuts the
back of T spawn).
"""

from __future__ import annotations

import base64
import html
import io
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PIL import Image, ImageDraw, UnidentifiedImageError

from pappascout.constants import seconds_label
from pappascout.domain.report import (
    MapPicture,
    ShortReplay,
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
    MATCH_NOT_INDEXED,
    OPPONENT_MISSING,
    ROUND_TYPE_ORDER,
    ROUTE_ARROW,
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
#: Story 5.2's replay only (the lead's decision 2): an HE as an orange ring,
#: a flash as a white flash, each shown this long from its burst.
HE_RADIUS = 11
FLASH_RADIUS = 9
FLASH_FILL = (255, 255, 255, 210)
#: A fire in the replay: larger than a player's dot, so the two are told
#: apart (the picture keeps :data:`FIRE_RADIUS`).
REPLAY_FIRE_RADIUS = 8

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
SITE_FI = "{site}-sitelle {seconds} s: {ways}"
SITE_DIED_FI = " ({died} kuoli)"
DIRECT_FI = "suoraan"
NO_SITE_FI = "ei sitellä {seconds} s mennessä"
LATER_FI = "myöhemmin {site}-sitellä {seconds} s"
BOMB_FI: dict[str, str] = {
    "exploded": "pommi räjähti",
    "defused": "pommi purettiin",
}
NO_ROUTE_FI = "{players} ilman reittiä"
SETUP_FI = "{seconds} s: {spots}"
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
    "sininen CT. Harmaa ympyrä = savu, oranssi = molotov tai poltto, "
    "kumpikin puhkeamisesta haihtumiseen pelin omien tapahtumien mukaan ja "
    "puhkeamiskohdassa; tuli, johon ei osunut yhtään syttymistä, ei ole "
    "kuvassa eikä rivillä; reunan väri = heittäjän puoli. Kuvan "
    "hetki: {picture} s freezetimen jälkeen tai {before} s ennen kierroksen "
    "ensimmäistä kuolemaa (kumman tahansa joukkueen), viimeisin näytepiste "
    "siihen mennessä. Näytepisteet {first}-{last} s{interval}; lohkossa "
    "enintään {rounds} kierrosta. T: sitelle mennyt = oma pelaaja nähty "
    "elossa sitellä näytepisteessä tai kuollut sitellä viimeiseen "
    "näytepisteeseen mennessä, sisääntulona viimeinen risteys ennen siteä "
    "(suoraan = ei risteystä aloituksen jälkeen); ({died_example}) = sitelle "
    "menneistä kuoli kierroksen aikana, sitellä tai muualla. {later} = "
    "viimeisen näytepisteen jälkeen oma pelaaja kuoli sitellä tai tappoi "
    "sieltä; viimeisen näytepisteen jälkeen sitelle mennyt, joka ei kuollut "
    "eikä tappanut sieltä, ei näy. {exploded} / {defused} = kierroksen "
    "voittotapa. Muut: ensimmäinen "
    "risteys {arrow} viimeinen paikka; T:n kuolemat (kuoli) koko "
    "kierrokselta. CT: sijainnit {picture} s näytepisteessä tai "
    "viimeisimmässä ennen sitä; CT:n kuolemat (kuoli) siihen näytepisteeseen "
    "mennessä. Utility: omat ({grenades}) {last} s asti; paikka on aina "
    "arvio."
)
LEGEND_INTERVAL_FI = " {seconds} sekunnin välein"
LEGEND_UNDATED_FI = (
    " Demot ilman päivämäärää tulevat päivättyjen jälkeen demon tunnisteen "
    "mukaan, eivät pelijärjestyksessä."
)
#: Story 5.2: the replay's words.
REPLAY_LEGEND_FI = (
    " Toisto: kierros freezetimen lopusta kierroksen loppuun, sijainnit "
    "{step} välein, ja piste liikkuu niiden välillä suoraan (viivaa ei "
    "piirretä); kerroksesta toiseen piste hyppää eikä liu'u, ja alle {dwell} s "
    "käynti toisessa kerroksessa piirretään ympäröivään kerrokseen. Aukon yli "
    "piste näkyy lähimmässä havaitussa kohdassa, ja se näkyy viimeiseen "
    "kohtaan, jossa pelaaja nähtiin elossa; kuvan ulkopuolinen piste "
    "piirretään kuvan reunaan. Piste "
    "valkoisella reunalla = {team}, tummalla reunalla = vastustaja; {names} "
    "näyttää joukkueen {team} pelaajien nimet. Risti = kuollut, "
    "kuolinhetkellä ja kuolinpaikalla. Harmaa = savu ja oranssi = tuli "
    "puhkeamisesta haihtumiseen (pelin omat tapahtumat), oranssi rengas = HE "
    "ja valkoinen välähdys = flash räjähdyskohdassa {burst} s ajan "
    "(piirtosääntö: peli kirjaa räjähdyksen hetkenä). Yksi toisto "
    "kerrallaan: toisen käynnistäminen pysäyttää edellisen."
)
#: The replay's track step when the demos' steps differ.
REPLAY_STEP_PER_DEMO_FI = "demon oman jäsennysaskeleen"
REPLAY_PLAY_FI = "Toista tai pysäytä"
REPLAY_TIME_FI = "Aika freezetimen lopusta"
REPLAY_SPEED_FI = "Nopeus"
REPLAY_NAMES_FI = "nimet"
#: The grenades' codes in the replay's JSON: the script draws by number.
REPLAY_GRENADE_CODE: dict[str, int] = {
    "smoke": 0,
    "molotov": 1,
    "incendiary": 1,
    "he": 2,
    "flashbang": 3,
}


def image_problem(data: bytes) -> str | None:
    """Why a guide image cannot be drawn on, or ``None`` when it can: the
    stage asks before it hands the bytes in, so a broken file costs the map
    its pictures and not the run (the lead's decision B9). A decompression
    bomb is refused as Pillow refuses it."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (
        OSError,
        UnidentifiedImageError,
        ValueError,
        Image.DecompressionBombError,
    ) as exc:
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


def _time(value: float) -> str:
    """A moment to a tenth, as the long report writes seconds
    (:func:`~pappascout.constants.seconds_label`: ``12``, ``28,7``) -- not as
    its medians, which always show a decimal (``12,0``): the short report's
    moments are mostly whole sample points."""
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


def _died(place: RoutePlace, died: bool) -> str:
    """A place, after ``kuoli`` when a death happened there."""
    return (ROUTE_DIED + " " if died else "") + _place(place)


def _t_line(short: ShortRound) -> list[str]:
    parts: list[str] = []
    if short.sites:
        parts.append(
            "; ".join(
                SITE_FI.format(
                    site=site.site,
                    seconds=_time(site.seconds),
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
        parts.append(NO_SITE_FI.format(seconds=_time(short.last_sample_seconds)))
    parts.extend(
        LATER_FI.format(site=later.site, seconds=_time(later.seconds))
        for later in short.later
    )
    if short.bomb is not None:
        parts.append(BOMB_FI[short.bomb])
    groups = []
    for group in short.groups:
        chain = [_place(group.start)] if group.start else []
        if group.end:
            chain.append(_died(group.end, group.died))
        groups.append(f"{group.players} " + f" {ROUTE_ARROW} ".join(chain))
    if short.players_without_route:
        groups.append(NO_ROUTE_FI.format(players=short.players_without_route))
    if groups:
        parts.append(", ".join(groups))
    return parts


def _ct_line(short: ShortRound) -> list[str]:
    if not short.setup or short.setup_seconds is None:
        return []
    spots = ", ".join(
        f"{spot.players} {_died(spot.place, spot.died)}" for spot in short.setup
    )
    return [SETUP_FI.format(seconds=_time(short.setup_seconds), spots=spots)]


def _line(short: ShortRound) -> str:
    """The one line. A part with no data is left out."""
    parts = _t_line(short) if short.side == "T" else _ct_line(short)
    by_type: dict[str, list[str]] = {}
    for use in short.utility:
        text = _place(use.place) + (f" ×{use.count}" if use.count > 1 else "")
        by_type.setdefault(use.grenade_type, []).append(text)
    parts.extend(
        f"{html.escape(_grenade(g))} " + ", ".join(t) for g, t in by_type.items()
    )
    return " · ".join(parts)


def _caption(short: ShortRound, rules: ShortReportRules) -> str:
    """When the picture is, and why, said plainly (a round with a picture
    has a moment)."""
    moment = short.moment_seconds
    assert moment is not None
    text = PICTURE_FI.format(seconds=_time(moment))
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


def _projector(
    picture: MapPicture, scale: float
) -> Callable[[float, float, int], tuple[float, float]]:
    """A position's pixel on the picture's floor ``floor`` (an index of
    :attr:`~pappascout.domain.report.MapPicture.floors`). Which floor a
    position is on is the domain's to say: a mark's by
    :meth:`~pappascout.domain.report.MapPicture.floor_of`, a replay step's by
    its track's ``floors``."""

    def pixel(x: float, y: float, floor: int) -> tuple[float, float]:
        px, py = picture.floors[floor].fit.pixel(x, y)
        return px * scale, py * scale

    return pixel


def _mark(
    pixel: Callable[[float, float, int], tuple[float, float]],
    picture: MapPicture,
    mark: ShortPosition,
) -> tuple[float, float]:
    return pixel(mark.x, mark.y, picture.floor_of(mark.z))


def _picture(
    short: ShortRound, picture: MapPicture, base: tuple[Image.Image, float]
) -> str:
    """The round's picture as a ``data:`` URI."""
    image, scale = base
    pixel = _projector(picture, scale)
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for grenade in short.grenades:
        x, y = _mark(pixel, picture, grenade)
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
        x, y = _mark(pixel, picture, player)
        draw.ellipse(
            (x - DOT_RADIUS, y - DOT_RADIUS, x + DOT_RADIUS, y + DOT_RADIUS),
            fill=SIDE_COLOUR[player.side],
            outline=(255, 255, 255),
            width=2,
        )
    for death in short.deaths:
        x, y = _mark(pixel, picture, death)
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
.replay{margin-top:.5rem;max-width:480px}
.replay canvas{display:block;width:100%;height:auto;border-radius:6px;
background:#1f2937}
.ctl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:4px}
.nm{font-size:.85rem;display:flex;align-items:center;gap:4px;min-height:44px}
.ctl button{min-width:44px;min-height:44px;font-size:1rem;border-radius:8px;
border:1px solid #d1d5db;background:#fff;color:#16181d}
.ctl input{flex:1;min-width:0;height:44px}
.clock{font-size:.85rem;min-width:4.2em;text-align:right;
font-variant-numeric:tabular-nums}
"""


def _round_meta(short: ShortRound, entry: PlayedMap | None) -> str:
    """The round's header line: the date as he wrote it (``dd.mm.yyyy``) and
    ``vs`` the opponent -- his form, not the long report's demo row -- with
    the long report's marks for what is missing (``MATCH_DATE_MISSING``,
    ``OPPONENT_MISSING``, ``MATCH_NOT_INDEXED``). **The demo's whole id is on
    every row a date does not tell apart**: a demo outside the index, and an
    indexed one with no date -- two undated matches against one opponent
    would otherwise read alike. With no entry on the map's demo list (a
    hand-edited ``report.json``) the row is the id alone:
    ``MATCH_NOT_INDEXED`` would be a claim about the index that the demo may
    well contradict, under another map (``view._route_heading``). Then the
    round and its outcome. The opponent is **stated** on the round's own
    row, looked up by its demo -- never grouped or sorted by (Story 4.10,
    ``tests/test_layering.py``)."""
    demo = html.escape(short.map_demo_id)
    if entry is None:
        meta = [demo]
    elif not entry.indexed:
        meta = [MATCH_NOT_INDEXED, demo]
    else:
        meta = [
            entry.played_on.strftime("%d.%m.%Y")
            if entry.played_on is not None
            else MATCH_DATE_MISSING,
            f"{VERSUS_FI} {html.escape(entry.opponent)}"
            if entry.opponent is not None
            else OPPONENT_MISSING,
        ]
        if entry.played_on is None:
            meta.append(demo)
    meta += [ROUND_FI.format(round_no=short.round_no), OUTCOME_FI[short.won]]
    return " · ".join(meta)


def _round(
    short: ShortRound,
    entry: PlayedMap | None,
    picture: MapPicture | None,
    base: tuple[Image.Image, float] | None,
    rules: ShortReportRules,
    replay: str | None,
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
        if replay is not None:
            out.append(replay)
    out.append("</div>")
    return out


def _replay_data(
    replay: ShortReplay,
    picture: MapPicture,
    pixel: Callable[[float, float, int], tuple[float, float]],
    map_index: int,
    names: list[str],
    name_of: Mapping[str, str | None],
) -> dict[str, Any]:
    """One round's replay in the script's form, projected to whole pixels:
    ``p`` the tracks (side, own, ``[x, y, ...]`` with ``null`` gaps, the
    name's index in ``names`` or ``null``, the floor-change steps
    :attr:`~pappascout.domain.report.ReplayTrack.jumps`), ``k`` the deaths,
    ``g`` the grenades (side, :data:`REPLAY_GRENADE_CODE`, x, y, burst,
    expiry), ``d`` the step, ``e`` the end and ``s`` the step count: the
    script draws the last step at ``e``, not at ``(s - 1) * d``.
    A scouted player's name is added to ``names`` once; a player with no
    name read has none (``render`` invents no substitute)."""

    def px(x: float, y: float, floor: int) -> list[int]:
        return [round(v) for v in pixel(x, y, floor)]

    def mark(m: ShortPosition) -> list[int]:
        return [round(v) for v in _mark(pixel, picture, m)]

    tracks = []
    for track in replay.tracks:
        flat: list[int | None] = []
        for point, floor in zip(track.steps(), track.floors):
            flat += [None, None] if point is None else px(*point[:2], int(floor))
        name = name_of.get(track.player_id) if track.player_id else None
        if name is not None and name not in names:
            names.append(name)
        tracks.append(
            [
                track.side,
                int(track.own),
                flat,
                None if name is None else names.index(name),
                track.jumps,
            ]
        )
    return {
        "m": map_index,
        "d": replay.step_seconds,
        "e": replay.end_seconds,
        "s": replay.step_count,
        "p": tracks,
        "k": [[d.side, *mark(d), d.seconds] for d in replay.deaths],
        "g": [
            [
                g.side,
                REPLAY_GRENADE_CODE[g.grenade_type],
                *mark(g),
                g.seconds,
                g.until_seconds,
            ]
            for g in replay.grenades
        ],
    }


def _replay_html(index: int) -> str:
    return (
        f"<div class='replay' data-r='{index}'><canvas></canvas>"
        f"<div class='ctl'><button class='play' aria-label='{REPLAY_PLAY_FI}'>"
        "\u25b6</button><input type='range' min='0' step='any' value='0' "
        f"aria-label='{REPLAY_TIME_FI}'><span class='clock'>0 s</span>"
        f"<button class='speed' aria-label='{REPLAY_SPEED_FI}'>1\u00d7</button>"
        f"<label class='nm'><input type='checkbox' class='names'> "
        f"{REPLAY_NAMES_FI}</label></div></div>"
    )


def _rgb(colour: Sequence[int]) -> str:
    if len(colour) == 4:
        return f"rgba({colour[0]},{colour[1]},{colour[2]},{colour[3] / 255:.2f})"
    return f"rgb({colour[0]},{colour[1]},{colour[2]})"


def _script_json(value: Any) -> str:
    """JSON safe inside a ``<script>`` element: ``<`` is escaped, so no value
    -- a player's name above all -- can write ``</script>`` or ``<!--``."""
    return json.dumps(value, separators=(",", ":")).replace("<", "\\u003c")


#: The replay's whole player: one canvas per round, drawn from the JSON
#: blob. No library. **One plays at a time**: starting one pauses the
#: others (the lead's decision 7). The names are canvas text, never markup.
_REPLAY_JS = """
(()=>{const D=JSON.parse(document.getElementById('replay-data').textContent);
const maps=D.maps.map(([s,w,h])=>{const i=new Image();i.src=s;return{i,w,h};});
const dpr=window.devicePixelRatio||1,pauses=[];
document.querySelectorAll('.replay').forEach(el=>{
const r=D.rounds[+el.dataset.r],M=maps[r.m],img=M.i,cv=el.querySelector('canvas'),
c=cv.getContext('2d'),play=el.querySelector('.play'),
bar=el.querySelector('input[type=range]'),clock=el.querySelector('.clock'),
speed=el.querySelector('.speed'),names=el.querySelector('.names'),
T=j=>j>=r.s-1?r.e:Math.min(j*r.d,r.e);
let t=0,on=false,last=null,rate=1;bar.max=r.e;
for(const p of r.p)p[4]=new Set(p[4]);
cv.width=M.w*dpr;cv.height=M.h*dpr;c.setTransform(dpr,0,0,dpr,0,0);
const ring=(x,y,rad,fill,edge,w)=>{c.beginPath();c.arc(x,y,rad,0,7);
if(fill){c.fillStyle=fill;c.fill();}c.lineWidth=w;c.strokeStyle=edge;c.stroke();};
const at=(tr,J)=>{const n=tr.length/2,
P=j=>j>=0&&j<n&&tr[2*j]!=null?[tr[2*j],tr[2*j+1]]:null;
const i=Math.floor(t/r.d);let p=i,q=i+1;
while(p>=0&&!P(p))p--;while(q<n&&!P(q))q++;
if(p<0)return null;if(q>=n)return t==T(i)?P(i):null;
if(p<i||q>i+1)return t-T(p)<=T(q)-t?P(p):P(q);
const A=P(i),B=P(q),a=(t-T(i))/(T(q)-T(i));if(J.has(q))return a<.5?A:B;
return[A[0]+(B[0]-A[0])*a,A[1]+(B[1]-A[1])*a];};
const draw=()=>{c.drawImage(img,0,0,M.w,M.h);
for(const[s,k,x,y,a,b]of r.g){if(k<2){if(t>=a&&(t<b||b==r.e))
ring(x,y,k?D.r.fire:D.r.smoke,k?D.fire:D.smoke,D.c[s],2);}
else if(t>=a&&t<a+D.burst){if(k==2)ring(x,y,D.r.he,null,D.he,3);
else ring(x,y,D.r.flash,D.flash,'#fff',2);}}
for(const[s,o,tr,n,J]of r.p){const p=at(tr,J);if(!p)continue;
const R=D.r.dot-(o?0:1),X=Math.min(Math.max(p[0],R),M.w-R),
Y=Math.min(Math.max(p[1],R),M.h-R);
ring(X,Y,R,D.c[s],o?'#fff':'#111',o?2:1.5);
if(n!=null&&names.checked){c.font='11px system-ui,sans-serif';
c.lineWidth=3;c.strokeStyle='#000';c.strokeText(D.n[n],X+8,Y+4);
c.fillStyle='#fff';c.fillText(D.n[n],X+8,Y+4);}}
for(const[s,x,y,k]of r.k)if(t>=k){const q=D.r.cross;
for(const[w,col]of[[5,'#000'],[3,D.c[s]]]){c.lineWidth=w;c.strokeStyle=col;
c.beginPath();c.moveTo(x-q,y-q);c.lineTo(x+q,y+q);c.moveTo(x-q,y+q);
c.lineTo(x+q,y-q);c.stroke();}}
clock.textContent=t.toFixed(1).replace('.',',')+' s';bar.value=t;};
const pause=()=>{on=false;play.textContent='\u25b6';};pauses.push(pause);
const step=now=>{if(!on)return;if(last===null)last=now;
t=Math.min(r.e,t+Math.max(0,now-last)/1000*rate);
last=now;draw();if(t>=r.e){pause();return;}requestAnimationFrame(step);};
play.onclick=()=>{if(on){pause();return;}for(const p of pauses)p();
on=true;play.textContent='\u275a\u275a';if(t>=r.e)t=0;last=null;
requestAnimationFrame(step);};
bar.oninput=()=>{t=+bar.value;draw();};names.onchange=draw;
speed.onclick=()=>{rate=rate>=4?1:rate*2;speed.textContent=rate+'\u00d7';};
img.complete?draw():img.addEventListener('load',draw);});})();
"""


def _blocks(rules: ShortReportRules) -> list[str]:
    """The rules' round types in the long report's block order."""
    return [t for t in ROUND_TYPE_ORDER if t in rules.round_types]


def _map_section(
    map_report: MapReport,
    images: Mapping[str, bytes],
    rules: ShortReportRules,
    collected: dict[str, Any],
    name_of: Mapping[str, str | None],
) -> list[str]:
    picture = map_report.picture
    data = images.get(picture.image) if picture is not None else None
    base = _base_image(data) if data is not None else None
    map_index = None
    if base is not None and any(r.replay for r in map_report.short_rounds or []):
        buffer = io.BytesIO()
        base[0].convert("RGB").save(buffer, format="JPEG", quality=72)
        # The canvas is sized by its own map's image: the maps' images are
        # not one height (measured: up to 21 px apart on the archive).
        collected["maps"].append(
            [
                "data:image/jpeg;base64,"
                + base64.b64encode(buffer.getvalue()).decode(),
                *base[0].size,
            ]
        )
        map_index = len(collected["maps"]) - 1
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
        for round_type in _blocks(rules):
            block = [
                r for r in rounds if r.side == side and r.round_type == round_type
            ]
            if not block:
                empty.append(BLOCK_FI[round_type])
                continue
            out.append(f"<h4>{BLOCK_FI[round_type]}</h4>")
            for short in block:
                replay = None
                if short.replay is not None and map_index is not None:
                    assert picture is not None and base is not None
                    collected["rounds"].append(
                        _replay_data(
                            short.replay,
                            picture,
                            _projector(picture, base[1]),
                            map_index,
                            collected["n"],
                            name_of,
                        )
                    )
                    replay = _replay_html(len(collected["rounds"]) - 1)
                out.extend(
                    _round(
                        short,
                        played.get(short.map_demo_id),
                        picture,
                        base,
                        rules,
                        replay,
                    )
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
        picture=seconds_label(rules.picture_seconds),
        before=seconds_label(rules.before_death_seconds),
        first=seconds_label(grid[0]) if grid else "?",
        last=seconds_label(grid[-1]) if grid else "?",
        interval=(
            LEGEND_INTERVAL_FI.format(
                seconds=seconds_label(rules.sample_interval_seconds)
            )
            if rules.sample_interval_seconds is not None
            else ""
        ),
        died_example=SITE_DIED_FI.strip(" ()").format(died="N"),
        later=LATER_FI.split(" ", 1)[0].capitalize(),
        exploded=BOMB_FI["exploded"].capitalize(),
        defused=BOMB_FI["defused"].split(" ", 1)[1],
        rounds=rules.rounds_per_block,
        arrow=ROUTE_ARROW,
        grenades=", ".join(_grenade(g) for g in rules.grenades),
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
        f"<p class='legend'>{html.escape(_legend(rules, undated))}"
        + (
            html.escape(
                REPLAY_LEGEND_FI.format(
                    step=REPLAY_STEP_PER_DEMO_FI
                    if rules.track_seconds is None
                    # Two decimals: a step at 63.9 Hz is 0.250391 s.
                    else f"{rules.track_seconds:.2f}".replace(".", ",") + " s",
                    dwell=seconds_label(rules.floor_dwell_seconds),
                    burst=seconds_label(rules.burst_seconds),
                    team=report.team.display_name,
                    names=REPLAY_NAMES_FI,
                )
            )
            if any(r.replay for m in report.maps for r in m.short_rounds or [])
            else ""
        )
        + "</p>",
    ]
    collected: dict[str, Any] = {"maps": [], "rounds": [], "n": []}
    name_of = {entry.player_id: entry.display_name for entry in report.team.roster}
    for map_report in report.maps:
        out.extend(_map_section(map_report, images, rules, collected, name_of))
    if collected["rounds"]:
        blob = {
            **collected,
            "burst": rules.burst_seconds,
            "c": {side: _rgb(colour) for side, colour in SIDE_COLOUR.items()},
            "smoke": _rgb(SMOKE_FILL),
            "fire": _rgb(FIRE_FILL),
            "he": _rgb(FIRE_FILL[:3]),
            "flash": _rgb(FLASH_FILL),
            "r": {
                "dot": DOT_RADIUS,
                "cross": CROSS_RADIUS,
                "smoke": SMOKE_RADIUS,
                "fire": REPLAY_FIRE_RADIUS,
                "he": HE_RADIUS,
                "flash": FLASH_RADIUS,
            },
        }
        out.append(
            "<script type='application/json' id='replay-data'>"
            + _script_json(blob)
            + f"</script><script>{_REPLAY_JS}</script>"
        )
    out.append("</main></body></html>")
    return "\n".join(out) + "\n"
