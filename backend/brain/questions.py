"""What a technician's question asks for, in the Brain's own terms (M2 B7d; docs/architecture/13-evidence-protocol.md
section 3, and the completion requirements of ADR-0011).

Every word of a question must be on the reviewed list below, or be the vehicle's own year, make or model. Any other word is
*not understood*, and the reply names it. So a part that the list does not know ("caliper") is never answered as another one.
No model decides here. What the voice model proposes, a word that is one letter away from a listed one, or the question without
the word that is not understood only leads to an **offer** ("Do you mean the wheel fastener torque?"), which the user must
confirm.

**Adding a phrase is a reviewed change.** A phrase must not be, or form with its neighbours, the name of a part, a car or a
quantity that the list does not have. "Plug", "engine", "suspension" and "manifold" alone are missing for that reason, and so
are "part", "size of", "kind", "type", "socket" and "cost" among the ordinary words: they ask for something else.

A follow-up takes what it does not say from ``topic``: the last understood question of the same call about the same vehicle
snapshot. The caller keeps it, and drops it when the call or the vehicle changes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, fields, replace
from typing import Any

POSITIONS = {"axle": ("front", "rear"), "side": ("left", "right"), "level": ("upper", "lower"), "depth": ("inner", "outer")}
COMPONENTS = {"wheel_fastener": "wheel fastener", "engine_oil": "engine oil", "oil_drain_plug": "oil drain plug",
              "oil_filter": "oil filter", "suspension_height": "suspension height",
              "intake_manifold_fastener": "intake manifold fastener", "camber_fastener": "camber fastener"}
PROPERTIES = {"torque": "torque", "fluid_capacity": "capacity", "dimension": "dimension", "tolerance": "tolerance"}
OPERATIONS = {"installation": "for installation", "inspection": "for inspection", "alignment": "for alignment",
              "oil_and_filter": "for an oil change with the filter", "oil_only": "for an oil change without the filter",
              "overhaul_fill": "for the fill after an overhaul", "general": "in general"}
SPECIFICATION, PROCEDURE = "specification", "procedure"


@dataclass(frozen=True)
class Question:
    """One understood question. ``operation`` may be absent: then the records decide (protocol section 3). A position that was
    not said is absent."""
    kind: str
    component: str
    property: str | None = None
    operation: str | None = None
    axle: str | None = None
    side: str | None = None
    level: str | None = None
    depth: str | None = None

    def spoken(self) -> str:
        """The subject, for every answer and every offer: "the front wheel fastener torque for installation"."""
        place = [value for name in POSITIONS if (value := getattr(self, name))]
        what = "procedure" if self.kind == PROCEDURE else PROPERTIES[self.property]
        return " ".join(["the", *place, COMPONENTS[self.component], what,
                         *([OPERATIONS[self.operation]] if self.operation else [])])


@dataclass(frozen=True)
class Unclear:
    """``reason``: ``word`` (``what`` is the word), ``not`` (the user seems to say what is not asked), ``not_covered`` (a part that the Brain does not know), ``missing`` or
    ``several`` (``what`` is the part of the question), or ``vehicle`` (about another car or variant: check it in the app).
    ``offer``: the question to confirm, if there is one."""
    reason: str
    what: str
    offer: Question | None = None


# --- The list --------------------------------------------------------------------------------------------------------

def _each(phrases: str, **meaning: str) -> dict[tuple[str, ...], dict[str, str]]:
    return {tuple(phrase.split()): meaning for phrase in phrases.replace("\n", ",").split(",") if phrase.strip()}


# Phrases to what they say. The longest one wins, so "oil filter" is never "oil". ``soft`` counts only if nothing else says it.
PHRASES: dict[tuple[str, ...], dict[str, str]] = {
    **_each("""wheel nut, wheel nuts, wheel bolt, wheel bolts, wheel lug, wheel lugs, wheel lug nut, wheel lug nuts, lug, lugs,
        lug nut, lug nuts, lugnut, lugnuts, lug bolt, lug bolts, wheel fastener, wheel fasteners""", component="wheel_fastener"),
    **_each("""engine oil, motor oil, oil, drain the oil, drain the engine oil, draining the oil,
        draining the engine oil""", component="engine_oil"),
    **_each("oil capacity, engine oil capacity, oil amount, oil fill amount, engine oil amount, engine oil fill, oil fill, how much oil, how much engine oil, how much motor oil",
            component="engine_oil", property="fluid_capacity"),
    **_each("""drain plug, drain plugs, drain bolt, drain bolts, oil drain plug, oil drain bolt, oil plug, oil pan drain plug,
        oil pan plug, oil pan drain bolt, sump plug, engine oil drain plug, engine drain plug, drain plug bolt, drain plug on the oil pan,
        engine oil drain bolt, engine oil plug, plug in the bottom of the oil pan, plug in the oil pan, plug at the bottom of the oil pan,
        sump drain plug, sump drain bolt, drain bolt on the oil pan, plug on the oil pan, drain plug for the oil pan, drain plug on the pan, drain plug in the oil pan""",
            component="oil_drain_plug"),
    **_each("oil filter, oil filters, engine oil filter, spin on filter, spin on oil filter, filter for the oil, filter for the engine oil, oil filter cartridge", component="oil_filter"),
    **_each("""ride height, ride heights, suspension height, suspension ride height, how high should the suspension,
        how high does the suspension, how high is the suspension, height of the suspension, how high should it sit, sitting height, trim height""", component="suspension_height"),
    **_each("how high should the front suspension, how high does the front suspension", component="suspension_height", axle="front"),
    **_each("how high should the rear suspension, how high does the rear suspension", component="suspension_height", axle="rear"),
    **_each("""intake manifold, intake manifold bolt, intake manifold bolts, intake manifold nut, intake manifold nuts,
        intake manifold fastener, intake manifold fasteners, intake bolts, bolts on the intake manifold, intake mani bolts,
        bolts for the intake manifold, nuts on the intake manifold, intake manifold hardware, intake manifold screw,
        intake manifold screws, inlet manifold, inlet manifold bolt, inlet manifold bolts, inlet manifold nut, inlet manifold nuts""",
            component="intake_manifold_fastener"),
    **_each("""camber bolt, camber bolts, camber fastener, camber fasteners, camber adjustment bolt, camber adjustment bolts,
        camber adjuster bolt, camber adjuster bolts, camber nut, camber nuts, camber adjusting bolt, camber adjusting bolts""",
            component="camber_fastener"),
    # Count only together with something else: see _question.
    **_each("wheel, wheels", soft="wheel"), **_each("engine, motor", soft="engine"), **_each("height, heights", soft="height"),
    **_each("""torque, torques, torqued, torque spec, torque specs, torque specification, torque value, torque figure, tq, how tight,
        tight, tightness, tighten, tightened, tightening, tightening torque, newton meters, newton meter, newton metres, nm,
        n m, newton metre, how hard, torque setting, torque number, right torque, correct torque,
        tightening spec, foot pounds, foot pound, foot lbs, ft lbs, ft lb, ftlbs, ft pounds, inch pounds, pound feet, torque wrench, torque down""", property="torque"),
    **_each("""capacity, quarts, quart, liters, liter, litres, litre, how many quarts, how many liters, how many litres, volume,
            quantity, how much volume, total volume, how full""", property="fluid_capacity"),
    **_each("how much, the fill", soft="how_much"),
    **_each("and tolerance, and the tolerance, and its tolerance, and what tolerance", property="tolerance", soft="and"),
    **_each("""tolerance, tolerances, plus or minus, how far off, how much variation, acceptable range, allowable range, range, variation,
        allowed difference, allowable variation, how far out of spec, how much difference, how much can it be off, how much can it vary, allowed to be off""", property="tolerance"),
    **_each("""dimension, dimensions, millimeters, millimeter, millimetres, mm, inches, how many inches, thread size, thread pitch,
        what size, what size thread, what thread, diameter, what diameter, how long is, how long are, how tall, how wide, how thick,
        length""", property="dimension"),
    **_each("""way to, proper way to, right way to, best way to, correct way to, procedure, steps, step by step, walk me through, talk me through, how do i, how do you, how to, how would i,
        how should i, instructions, tightening sequence, tightening order, tightening pattern, torque sequence, star pattern,
        what order do i, in what order, what sequence, what pattern, what order, sequence, pattern, star pattern, which order, which sequence, how can i,
        how would you, how we, how do we""", kind=PROCEDURE),
    **_each("how do i check, how do you check, how to check, way to check, how do i inspect, how do you inspect, how to inspect",
            kind=PROCEDURE, operation="inspection"),
    **_each("spec, specs, specification, specifications, value, number, figure", kind=SPECIFICATION),
    **_each("""install, installs, installing, installation, installed, reinstall, reinstalling, back on, put on, putting on,
        putting back on, back in, refit, refitting, going back on, reinstallation, going on now, back in right, going back in, screw on, bolt back up""", operation="installation"),
    **_each("in general, general", operation="general"),
    **_each("inspection, inspect, inspecting", operation="inspection"),
    **_each("alignment, aligning, align, wheel alignment, doing an alignment, an alignment", operation="alignment"),
    **_each("""with filter, with the filter, with a filter, with new filter, with a new filter, with a fresh filter,
        with the filter change, with filter change, including filter, including the filter, plus filter, and filter,
        and the filter, oil and filter change, with the oil filter, with an oil filter, with oil filter,
        with a new oil filter, including the oil filter, oil and filter service, oil and a filter, oil and the filter, oil and filter,
        new filter 's on, new filter is on, new filter on, filter too, filter as well""", operation="oil_and_filter"),
    **_each("""without filter, without the filter, without a filter, no filter, no filter change, without changing the filter,
        not changing the filter, without the oil filter, oil only, just the oil no filter, without a filter change, not touching the filter, not doing the filter, not replacing the filter,
        not swapping the filter, leaving the filter, leaving the old filter, not the filter, keeping the filter, keeping the old filter, filter is not replaced,
        filter stays, filter is staying, reusing the filter""",
            operation="oil_only"),
    **_each("""after a rebuild, after an overhaul, after overhaul, after rebuild, after the rebuild, after engine rebuild,
        after an engine rebuild, after the overhaul, freshly rebuilt engine, dry fill, dry engine, rebuilt engine, bone dry, been rebuilt,
        just rebuilt, after a full rebuild, after a full overhaul, after a full engine rebuild, after a full engine overhaul,
        after an engine overhaul, after engine overhaul, completely dry, totally dry, dry motor, empty engine, rebuilt motor""",
            operation="overhaul_fill"),
    **_each("front, fronts, front axle, up front", axle="front"), **_each("rear, rears, rear axle, back, out back, back end, rear end, in the back, in back", axle="rear"),
    **_each("left, left side, left hand side", side="left"), **_each("right side, right hand side, right", side="right"),
    **_each("upper, top, uppers", level="upper"), **_each("lower, bottom, lowers", level="lower"),
    **_each("inner", depth="inner"), **_each("outer", depth="outer"),
}
# Says nothing about the subject.
FILLER = _each("""a, about, again, ah, all, all five, all four, all right, alright, also, am, an, and, any, anyway, are, at, be,
    bro, bud, buddy, by, can, carvis, change, changing, check, checking, could, do, doing, does, down, dude, er, exactly, fast,
    find, for, from, get, gimme, give, go, goes, going, gonna, gotta, got, grab, ok, okay, good, guess, had, have, hello, help,
    hey, hi, hmm, how about, how many, i, if, in, is, it, its, job, just, kinda, know, let, like, look, looking, look up, man,
    may, me, my, need, now, of, oh, on, one, please, proper, pull up, put, putting, quick, quickly, real quick, really,
    recommended, remind, required, right now, run, running, say, says, set, should, show, so, some, somebody, sorry, still,
    supposed, take, takes, tell, thanks, thank you, that, the, them, there, these, they, thing, things, this, those, to, um, uh,
    up, use, using, vehicle, car, wanna, want, was, we, well, what, what about, whats, when, which, will, with, would, yeah, yo,
    you, your, real, number again, the manual say, for me, i am, 's, 're, 've, 'm, 'd, 'll, correct, per, actually, fill, hold,
    holds, refill, refilling, under, here, today, then, let me, lemme, though, hit, supposed to be, gets, be at, replace,
    replacing, swap, swapping, swapped, new, sit, sitting, sits, do they get, shop, called, calls, call, could you, as, where,
    whole, go to, are right, is right, right number, right spec, right value, bottom line, from the top, crank down, crank it, crank them, crank these, crank those, cranking down, cranking it, cranking them, snug, plz, pls, ya, sir, hang on, one sec, right so, right ok, right okay, right then, actual, normal, stock, factory, been, pour, measure,
    measured, measuring, measurement, high, low, anybody, someone, guys, wondering, curious, know what, also what, every, each, quick question, question, got a""", ignore="")
# Ordinary words that say nothing about a car's parts, so that what is told around a question is no obstacle.
ORDINARY = frozenset("""allowed filling replacement could fresh ol y hand overtightened undertightened loosened fancy cold hot 'cause 'em 't able above absolutely across after afternoon ago ahead ain almost along already although always among
    anymore anything anyways apparently aren around aside ask asked asking away awesome awful bad basically because
    before begin behind being believe below besides best better between bit blimey bloody book boss both boy bring
    brought buying came cannot care careful carefully cause certain cheers chief clean cleaned cleaning clear close
    come comes coming completely confirm cool cos couldn couple coworker crazy customer cuz damn darn day days dear
    decent definitely did didn different difficult doc doesn don done double doubt drained draining drip dropped
    during each early easy either else end ended enough especially even evening ever everybody everyone everything
    exact fellas fellow few figure figured final finally fine finish finished finishing first fixing folks follow
    following forever forget forgot friend full fully further garage gave getting give given glad gloves god goodness
    great gun guy hadn half hand hands happen happened happening happy hard hardly hasn hate haven he hear heard her
    here hers him himself his hit holding honestly hopefully hour hours however huh idea immediately impact inspecting
    instead into isn jeez jobs keep keeps knew knows lad lads last lately later lazy least leave less lets little
    long lord lot lots loud love luck made make makes making many mate matter maybe mean meant mention mentioned mercy
    mess messed messing middle mind minute minutes miss mister moment more morning most mostly much must myself near
    nearly neat never next nice night nobody none nope nothing noticed nowhere obviously old once ones only onto or
    order other otherwise ought our ours out over own partner past perfect perfectly perhaps person piece place plain
    point poor possible possibly pretty probably problem promise properly quite rather reach read reading ready
    realize reason reckon remember repeat reset rest roughly round safe said same saw saying sec second seconds see
    seeing seem seems seen serious seriously several she shoot short shouldn simple simply since sitting slow slowly
    small somehow someplace something sometime sometimes soon spot staring start started starting stay stick stop
    stopped straight strip stripped stripping stuck stuff stupid such super suppose sure sweet taking talk talking
    team telling ten than their theirs themselves think thinking thought through till time times tip today together
    told tomorrow tonight too took totally touch touched touching tough toward towards tried trouble true truly trust
    try trying twice typical typically uhh umm understand unless until us usual usually verify very wait waiting walk
    wants wasn way week weird went were weren whatever whatnot where whereas wherever whether while who whoever whole
    why wise won wonder wondered word work worked working world worried worry worse worst wouldn write wrong yall yep
    yes yesterday yet yourself zip""".split())
# What follows one of these may be what is *not* asked: a part, a place or an operation directly behind it is not understood.
NOT = frozenset("not no never without except instead isn aren don doesn didn won wasn weren ain".split())
REACH = 5
UNITS = frozenset("pounds pound lbs lb ftlbs meters meter metres metre nm quarts quart liters liter litres litre millimeters millimeter "
                  "millimetres mm inches".split())
NUMBERS = frozenset("""one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen
    eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred oh""".split())
HARDWARE_TORQUE = _each("bolts go to, nuts go to, bolts get, nuts get", hardware="bolts", property="torque")
NOT_KNOWN = _each("""right and, right so, right what, right how, right carvis, no no, no sorry, no wait, not sure, not certain, don 't know, dont know, do not know, don 't remember, do not remember, can 't remember, can 't find,
    don 't have the number, don 't have the spec, don 't have the torque, don 't wanna, don 't want to, not too""", ignore="")
# Generic hardware: it needs a part that is fastened. "The oil filter bolts" are not the oil filter.
HARDWARE = _each("bolt, bolts, nut, nuts, fastener, fasteners, hardware", hardware="bolts")
# Parts, fluids and jobs outside the Brain's subjects, so that the reply can say so and nothing is offered instead.
NOT_COVERED = frozenset("""abs arm axle ball battery bearing bearings belt brake brakes bracket caliper calipers cam clutch
    coil converter coolant crank cranking crankshaft cv cylinder diff differential exhaust flywheel fuel gasket gear head hose hub joint
    knuckle gearbox transfer wiper alternator seal mount mounts pad pads pan pulley pump radiator rack rotor rotors sensor shaft shock shocks spark stabilizer starter
    strut struts subframe sway thermostat throttle tie timing tire tires transaxle transmission turbo valve water housing cap
    remove removing removal""".split())
# Other makes, so that the reply can be about the vehicle. Not complete, and it need not be: another name is not understood.
OTHER_MAKES = frozenset("""acura audi bmw buick cadillac chevrolet chevy chrysler corolla civic dodge ford gmc honda hyundai
    infiniti jeep kia lexus lincoln mazda mercedes mini mitsubishi nissan porsche ram subaru tesla toyota volkswagen volvo vw
    camry accord f150 silverado""".split())
# What a vehicle attribute's text means, for that attribute only. No entry: unmapped, which is "not known" and never "other".
ATTRIBUTES: dict[str, dict[str, str]] = {
    "transmission": {**dict.fromkeys(("cvt", "cvt transmission", "continuously variable transmission"), "cvt"),
                     **dict.fromkeys(("6mt", "6 mt", "6 speed manual", "six speed manual", "6 speed manual transmission"), "6mt")},
    "drivetrain": {**dict.fromkeys(("awd", "all wheel drive"), "awd"), **dict.fromkeys(("fwd", "front wheel drive"), "fwd"),
                   **dict.fromkeys(("rwd", "rear wheel drive"), "rwd"), **dict.fromkeys(("4wd", "four wheel drive"), "4wd")},
}
# What may stand directly behind the car's name. Other small words make it another car: "Lexus IS", "BMW i", "Model A".
AFTER_THE_CAR = frozenset("'s for on please what how and with when need the my".split())
YES = frozenset({"yes", "yeah", "yep", "yup", "correct", "sure", "right", "exactly", "that is right", "that 's right",
                 "yes please", "yeah please", "yes that one", "yes that 's right", "yes it is", "yes i do", "yeah that one"})

_LIST = {**{(word,): {"ignore": ""} for word in ORDINARY | (NOT - {"without", "except"})}, **FILLER, **NOT_KNOWN, **HARDWARE, **HARDWARE_TORQUE, **PHRASES}
_ATTRIBUTE_PHRASES = {tuple(re.findall(r"[a-z]+|[0-9]+", text)): (name, code)
                      for name, table in ATTRIBUTES.items() for text, code in table.items()}
_WORDS = frozenset(word for phrase in (*HARDWARE, *PHRASES) for word in phrase)
_TOKEN = re.compile(r"[a-z]+|[0-9]+|'[a-z]+|[^\s]")
_STRAIGHT = str.maketrans({"’": "'", "‘": "'", "–": "-", "—": "-", "‑": "-", "·": " ", "_": " "})
_YEAR = re.compile(r"(?:19|20|21)[0-9]{2}")
# What a follow-up about another part may take from the last question: only what that part has.
OF_THE_OIL, OF_THE_HEIGHT = {"fluid_capacity"}, {"dimension", "tolerance"}
FASTENERS = {name for name in COMPONENTS if name.endswith("_fastener")} | {"oil_drain_plug"}


def tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in _TOKEN.findall(text.translate(_STRAIGHT).lower()) if t not in "-,.?!;:()/\"")


def attribute_code(name: str, text: str) -> str | None:
    """The key that a vehicle attribute's text means, or ``None``: unmapped."""
    found = _ATTRIBUTE_PHRASES.get(tokens(text))
    return found[1] if found and found[0] == name else None


def says_yes(text: str) -> bool:
    """Whether the whole utterance confirms an offer, and nothing more."""
    return " ".join(tokens(text)) in YES


# --- Understanding ---------------------------------------------------------------------------------------------------

def understand(text: str, vehicle: dict[str, Any], topic: Question | None = None,
               proposal: dict[str, str] | None = None) -> Question | Unclear:
    """``vehicle``: the confirmed snapshot (year, make, model, attributes). ``proposal``: component, operation and property as
    the voice model read them; used for an offer only."""
    words = _numbers(tokens(text))
    found = _read(words, vehicle, topic)
    if isinstance(found, Question) or found.reason in ("vehicle", "several"):
        return found
    if found.reason == "not_covered":
        # "The tire is on, what's the lug torque": offered only if the rest and the voice model name the same question.
        heard = _read(tuple(w for w in words if w not in NOT_COVERED), vehicle, None)
        same = isinstance(heard, Question) and proposal and (proposal.get("component"), proposal.get("property")) == (
            heard.component, heard.property)
        return replace(found, offer=heard) if same else found
    offers: set[Question] = set()
    if found.reason == "word":
        offers = {q for near in _near(found.what) if isinstance(
            q := _read(tuple(near if w == found.what else w for w in words), vehicle, topic), Question)}
        if not offers and isinstance(q := _read(words, vehicle, topic, skip=True), Question):
            offers = {q}
    if not offers and proposal:
        offers = {q} if (q := _proposed(proposal)) else set()
    return replace(found, offer=offers.pop()) if len(offers) == 1 else found


def _numbers(words: tuple[str, ...]) -> tuple[str, ...]:
    """A spoken year becomes its number, and a spoken amount before its unit ("eighty or ninety foot pounds") goes away: the
    user asks whether it is right, and the answer says what is."""
    value = {word: n for n, word in enumerate("""zero one two three four five six seven eight nine ten eleven twelve thirteen
        fourteen fifteen sixteen seventeen eighteen nineteen""".split())} | {
        word: 10 * n for n, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}

    def two(at: int) -> tuple[int, int]:
        """(The number below 100 that begins here, how many words it has)."""
        first = value.get(words[at], 0) if at < len(words) else 0
        last = value.get(words[at + 1], 0) if first >= 20 and at + 1 < len(words) else 0
        return (first + last, 2) if 1 <= last <= 9 else (first, 1)
    out: list[str] = []
    at = 0
    while at < len(words):
        length = 0
        if words[at] in ("nineteen", "twenty"):
            year, length = two(at + 1)
            length = length + 1 if year >= 10 else 0
            year += 100 * value[words[at]]
        elif words[at:at + 2] == ("two", "thousand"):
            at_year = at + 2 + (words[at + 2:at + 3] == ("and",))
            year, length = two(at_year)
            year, length = 2000 + year, at_year - at + (length if year else 0)
        if length:
            out.append(str(year))
            at += length
            continue
        end = at
        while end < len(words) and (words[end] in NUMBERS or words[end].isdigit() and len(words[end]) < 4
                                    or end > at and words[end] in ("or", "to", "and", "a", "point", "half")):
            end += 1
        if end > at and any("property" in PHRASES.get(words[end:end + n], {}) and words[end + n - 1] in UNITS
                            for n in (1, 2) if end + n <= len(words)):
            at = end
            continue
        out.append(words[at])
        at += 1
    return tuple(out)


def _read(words: tuple[str, ...], vehicle: dict[str, Any], topic: Question | None, skip: bool = False) -> Question | Unclear:
    """``skip``: without the words that are not understood, if the rest names a part by itself. For an offer only."""
    said: dict[str, set[str]] = {}
    unknown, behind_the_car, at, negated, part_ended = None, False, 0, -REACH, -1  # part_ended: where a part's name ended
    own = {tokens(str(vehicle[name])) for name in ("make", "model")}
    attributes = {name: attribute_code(name, str(value.get("value"))) for name, value in (vehicle.get("attributes") or {}).items()
                  if value.get("state") == "known"}
    longest = max(map(len, (*_LIST, *_ATTRIBUTE_PHRASES, *own)))
    while at < len(words):
        for length in range(min(longest, len(words) - at), 0, -1):
            phrase = words[at:at + length]
            if phrase in own or phrase == (str(vehicle["year"]),):
                behind_the_car = True
                break
            if phrase in _ATTRIBUTE_PHRASES:
                name, code = _ATTRIBUTE_PHRASES[phrase]
                if attributes.get(name) != code:
                    return Unclear("vehicle", " ".join(phrase))
                behind_the_car = True
                break
            if phrase in _LIST and not (behind_the_car and "ignore" in _LIST[phrase] and phrase[0] not in AFTER_THE_CAR):
                if at - negated < REACH and {"component", "operation", *POSITIONS} & set(_LIST[phrase]):
                    return Unclear("not", words[negated])
                for name, value in _LIST[phrase].items():
                    said.setdefault(name, set()).add(value)
                if phrase[0] in NOT and len(phrase) == 1 and "ignore" in _LIST[phrase] and (at or phrase != ("no",)):  # "no, the front"
                    negated = at
                behind_the_car = False
                if "component" in _LIST[phrase]:
                    part_ended = at + length
                break
        else:
            length, word = 1, words[at]
            if word in OTHER_MAKES or _YEAR.fullmatch(word):
                return Unclear("vehicle", word)
            if any(word in name for name in own):
                return Unclear("vehicle", word)  # "the Sim Two"
            if skip and (behind_the_car or word in _WORDS or len(word) == 1 or word.isdigit() or at and at == part_ended
                         or any("component" in _LIST.get(words[at + 1:at + 1 + n], {}) for n in range(1, longest + 1))):
                return Unclear("word", word)  # perhaps another variant, or a part with a longer name: "the oil cooler"
            if unknown is None or (word in NOT_COVERED and unknown not in NOT_COVERED):
                unknown = word
            behind_the_car = False
        at += length
    if unknown is not None and not (skip and "component" in said):
        return Unclear("not_covered" if unknown in NOT_COVERED else "word", unknown)
    return _question(said, topic)


def _question(said: dict[str, set[str]], topic: Question | None) -> Question | Unclear:
    soft = said.get("soft", set())
    if "kind" in said and len(said["kind"]) == 2:  # "the specs and the steps"
        return Unclear("several", "kind")
    if "and" in soft and "suspension_height" in said.get("component", ()):
        return Unclear("several", "property")  # "the ride height and the tolerance": the height itself is asked too
    for name in ("component", "property", "operation", *POSITIONS):
        if len(said.get(name, ())) > 1:
            others = said[name] - {"engine_oil"}
            offer = None
            if name == "component" and len(others) == 1 and said.get("property") == {"torque"}:  # the oil itself has none
                offer = _question({**said, name: others}, None)
            return Unclear("several", name, offer if isinstance(offer, Question) else None)
    q = {name: next(iter(values)) for name, values in said.items() if name not in ("soft", "hardware", "ignore")}
    if "component" not in q and "wheel" in soft and q.get("property") == "torque" and q.get("operation") in (None, "installation"):
        q["component"] = "wheel_fastener"  # "torque for the wheels", "the bolts on the wheel"
    if "hardware" in said and q.get("component") not in FASTENERS:
        return Unclear("word", "bolts")  # which ones? never those of the last question, or of a part that is not fastened
    if not q and not soft:
        return Unclear("missing", "component")
    if "component" not in q and q.get("property") == "fluid_capacity" and q.get("operation") in (
            "oil_and_filter", "oil_only", "overhaul_fill"):
        q["component"] = "engine_oil"  # "oil and filter change, how many quarts"
    if "component" not in q:
        # "The engine torque" is not that of the last question's part, and neither is "the height" or "the wheel".
        if topic is None or "engine" in soft or ("wheel" in soft and topic.component != "wheel_fastener") or (
                "height" in soft and topic.component != "suspension_height"):
            return Unclear("missing", "component")
        old = {f.name: getattr(topic, f.name) for f in fields(topic)}
    elif topic and topic.component == q["component"] and len(q) == 1 and not soft:
        return Unclear("missing", "property")  # "when do I change the oil": nothing new is said that we understand
    else:
        kept = {"engine_oil": {None} | OF_THE_OIL, "suspension_height": OF_THE_HEIGHT}.get(
            q["component"], {None, "torque", "dimension", "tolerance"})  # None: a procedure
        old = {"kind": topic.kind, "property": topic.property} if topic and topic.property in kept else {}
        if topic and topic.component == q["component"]:
            old = {f.name: getattr(topic, f.name) for f in fields(topic)}
    component = q.get("component") or old["component"]
    if "property" not in q and "how_much" in soft and component == "engine_oil":
        q["property"] = "fluid_capacity"
    if "height" in soft and "property" not in q and component == "suspension_height":
        q["property"] = "dimension"
    if q.get("kind") != PROCEDURE and "property" in q:
        q["kind"] = SPECIFICATION
    merged = {**{k: v for k, v in old.items() if v}, **q}
    if merged.get("kind") == PROCEDURE:
        merged.pop("property", None)
    elif "property" not in merged and component == "suspension_height":
        merged["property"] = "dimension"  # the height itself
    if merged.get("kind") != PROCEDURE and "property" not in merged:
        return Unclear("missing", "property")
    return Question(**{"kind": SPECIFICATION, **merged})


# --- Offers ----------------------------------------------------------------------------------------------------------

def _near(word: str) -> set[str]:
    """The words of the subjects that are one letter away, for a word that is long enough to be a slip of one."""
    if len(word) < 5 or not word.isalpha():
        return set()
    letters = "abcdefghijklmnopqrstuvwxyz"
    cuts = [(word[:i], word[i:]) for i in range(len(word) + 1)]
    return _WORDS & ({a + b[1:] for a, b in cuts if b} | {a + c + b[1:] for a, b in cuts if b for c in letters}
                     | {a + c + b for a, b in cuts for c in letters} | {a + b[1] + b[0] + b[2:] for a, b in cuts if len(b) > 1})


def _proposed(proposal: dict[str, str]) -> Question | None:
    """The voice model's reading as a question, if each part of it is one of ours and nothing is missing."""
    component, name, operation = (proposal.get(key) or None for key in ("component", "property", "operation"))
    if component not in COMPONENTS or name not in PROPERTIES or (operation and operation not in OPERATIONS):
        return None
    return Question(SPECIFICATION, component, name, operation)
