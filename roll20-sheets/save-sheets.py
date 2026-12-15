#!/usr/bin/env python3
"""Save the characters from a Roll20 Sheet Export as files.

In Roll20, run !sheet-export as the GM (see sheet-export.js next to this
file), open the "Sheet Export" handout, choose Edit, select all of its text and
copy it. Then run this script: it reads the clipboard and writes each
character as NAME.json (everything on the sheet) and NAME.md (a readable
character sheet).
"""

from __future__ import annotations

import argparse
import ast
import html
import math
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "characters"
FORMAT_PREFIX = "roll20-sheet-export/"

SPELL_LEVELS = ["Cantrips", "1st level", "2nd level", "3rd level", "4th level",
                "5th level", "6th level", "7th level", "8th level", "9th level"]
SLOT_NAMES = ["CANTRIP", "FIRST", "SECOND", "THIRD", "FOURTH", "FIFTH", "SIXTH", "SEVENTH", "EIGHTH", "NINTH"]


class ExportError(Exception):
    """A problem with the input, explained for the person running the script."""


# --- Reading the export -------------------------------------------------------


def read_clipboard() -> str:
    if sys.platform == "darwin":
        command = ["pbpaste"]
    elif sys.platform == "win32":
        command = ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"]
    elif shutil.which("wl-paste"):
        command = ["wl-paste", "--no-newline"]
    else:
        command = ["xclip", "-selection", "clipboard", "-o"]
    try:
        result = subprocess.run(command, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ExportError(
            f"Could not read the clipboard ({exc}). Save the text to a file and pass its name instead."
        ) from None
    return result.stdout.decode("utf-8", errors="replace")


def parse_export(text: str, source: str) -> dict:
    """Find the export inside text copied from the handout."""
    # Copying from a web page can turn spaces into non-breaking ones.
    text = text.replace("\u00a0", " ")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ExportError(
            f"{source} does not contain a sheet export. In Roll20, open the Sheet Export handout, "
            "choose Edit, select all of its text and copy it."
        )
    try:
        document = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ExportError(
            f"{source} holds only part of a sheet export (the text breaks off at character {exc.pos}). "
            "Copy the whole handout again: choose Edit, select all, then copy."
        ) from None
    if not isinstance(document, dict) or not str(document.get("format", "")).startswith(FORMAT_PREFIX):
        raise ExportError(f"{source} is not a sheet export from sheet-export.js.")
    return document


def collect(documents: list[dict]) -> list[dict]:
    """The characters from one or more exports, warning about missing parts."""
    seen: dict[str, set[int]] = {}
    characters: dict[str, dict] = {}
    for document in documents:
        run = document.get("exportedAt", "")
        seen.setdefault(run, set()).add(int(document.get("part", 1)))
        total = int(document.get("parts", 1))
        for character in document.get("characters", []):
            characters[character["id"]] = character
        missing = sorted(set(range(1, total + 1)) - seen[run])
        if missing and document is documents[-1]:
            names = ", ".join(f"Sheet Export ({n} of {total})" for n in missing)
            print(f"Note: this export was split over {total} handouts and these were not given: {names}.",
                  file=sys.stderr)
    return list(characters.values())


# --- Small helpers ------------------------------------------------------------


def decode(value):
    """Undo the JSON-in-a-string encoding that the 2024 sheet uses for parts of its data."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped[:1] in ("{", "[") and stripped[-1:] in ("}", "]"):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                return value
    return value


def deep_decode(value):
    value = decode(value)
    if isinstance(value, dict):
        return {key: deep_decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [deep_decode(item) for item in value]
    return value


class _TextFromHtml(HTMLParser):
    BLOCKS = {"p", "div", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def text_of(value) -> str:
    """Plain text from a value that may be HTML."""
    if value is None:
        return ""
    text = str(value)
    if "<" in text and ">" in text:
        parser = _TextFromHtml()
        parser.feed(text)
        text = "".join(parser.parts)
    else:
        text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def cell(value) -> str:
    """A value for one cell of a Markdown table."""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return text_of(value).replace("|", "\\|").replace("\n", "<br>")


def quote(text: str) -> list[str]:
    return [f"> {line}" if line else ">" for line in text.splitlines()]


def file_name(name: str, used: set[str]) -> str:
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .") or "Unnamed"
    candidate, number = base, 2
    while candidate.lower() in used:
        candidate = f"{base} ({number})"
        number += 1
    used.add(candidate.lower())
    return candidate


# --- The 2024 sheet -----------------------------------------------------------


def beacon_store(character: dict) -> dict | None:
    for attribute in character.get("attributes", []):
        if attribute.get("name") == "store":
            store = deep_decode(attribute.get("current"))
            return store if isinstance(store, dict) else None
    return None


ABILITIES = ["strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"]
SKILLS = {
    "acrobatics": "Dex", "animal_handling": "Wis", "arcana": "Int", "athletics": "Str", "deception": "Cha",
    "history": "Int", "insight": "Wis", "intimidation": "Cha", "investigation": "Int", "medicine": "Wis",
    "nature": "Int", "perception": "Wis", "performance": "Cha", "persuasion": "Cha", "religion": "Int",
    "sleight_of_hand": "Dex", "stealth": "Dex", "survival": "Wis",
}
COINS = [("pp", "pp"), ("gp", "gp"), ("ep", "ep"), ("sp", "sp"), ("cp", "cp")]
FEATURE_GROUPS = [("Class", "Class features"), ("Subclass", "Subclass features"), ("Species", "Species traits"),
                  ("Background", "Background"), ("Feat", "Feats")]
ACTION_TYPES = ["Action", "Bonus Action", "Reaction", "Free Action"]


def number(value):
    """A number from a value the sheet may give as text, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def signed(value) -> str:
    n = number(value)
    if n is None:
        return str(value)
    return f"{int(n):+d}" if n == int(n) else f"{n:+g}"


def current_max(value):
    """(current, max) from a worked-out value that may be {"current", "max"} or a single number."""
    if isinstance(value, dict):
        return value.get("current"), value.get("max")
    return value, None


def ordered(items: list[dict], *orders) -> list[dict]:
    """Items in the order the sheet shows them, then any it does not list, oldest first.

    The sheet's display orders are incomplete (they can leave out most of a
    character's spells), so they are only used for sorting."""
    rank: dict[str, int] = {}
    for listing in orders:
        listing = decode(listing)
        for uid in listing if isinstance(listing, list) else []:
            rank.setdefault(uid, len(rank))
    return sorted(items, key=lambda item: (rank.get(item["_uid"], len(rank)), item.get("createdTime") or 0))


def components(spell: dict) -> str:
    parts = decode(spell.get("components")) or {}
    if not isinstance(parts, dict):
        return ""
    found = [letter for key, letter in (("verbal", "V"), ("somatic", "S")) if parts.get(key)]
    if parts.get("material"):
        material = text_of(parts.get("materialDescription"))
        found.append(f"M ({material})" if material else "M")
    return ", ".join(found)


def flat_value(item: dict):
    formula = decode(item.get("valueFormula")) or {}
    return formula.get("flatValue") if isinstance(formula, dict) else None


FORMULA_FUNCTIONS = {"max": max, "min": min, "floor": math.floor, "ceil": math.ceil, "round": round, "abs": abs}


def evaluate(formula: str, values: dict):
    """Work out a sheet formula such as "max(@{charisma_mod},1)", or None if it cannot be."""
    text = re.sub(r"@\{([^}]+)\}", lambda m: str(number(values.get(m.group(1))) if number(values.get(m.group(1)))
                                                   is not None else "x"), str(formula))

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = walk(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            left, right = walk(node.left), walk(node.right)
            operations = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
                          ast.Div: lambda a, b: a / b, ast.FloorDiv: lambda a, b: a // b}
            if type(node.op) in operations:
                return operations[type(node.op)](left, right)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORMULA_FUNCTIONS
                and not node.keywords):
            return FORMULA_FUNCTIONS[node.func.id](*(walk(arg) for arg in node.args))
        raise ValueError("unsupported formula")

    try:
        result = walk(ast.parse(text, mode="eval"))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError):
        return None
    return int(result) if float(result).is_integer() else result


def at_level(item: dict, integrants: dict, level) -> dict:
    """An attack or damage entry with the changes the sheet makes at the character's level
    (cantrips gain dice and beams as the character levels up)."""
    item = dict(item)
    for uid in decode(item.get("childIDs")) or []:
        change = integrants.get(uid)
        if (not isinstance(change, dict) or change.get("type") != "Upcasting" or change.get("_enabled") is False
                or change.get("mode") != "Specific Character Level" or not level
                or (number(change.get("level")) or 0) > level):
            continue
        field = str(change.get("target", "")).removeprefix("$.")
        if not field:
            continue
        if change.get("changeMode") == "Override":
            item[field] = change.get("value")
        elif number(change.get("value")) is not None:
            item[field] = (number(item.get(field)) or 0) + number(change["value"])
    return item


def describe_beacon(character: dict, store: dict) -> list[str]:
    integrants = decode(store.get("integrants")) or {}
    if isinstance(integrants, dict):
        integrants = decode(integrants.get("integrants", integrants))
    if not isinstance(integrants, dict):
        integrants = {}
    by_type: dict[str, list[dict]] = {}
    for uid, item in integrants.items():
        if isinstance(item, dict) and item.get("_enabled", True) is not False:
            by_type.setdefault(str(item.get("type", "Other")), []).append({**item, "_uid": uid})
    values = ((character.get("computed") or {}).get("values")) or {}
    section = lambda key: decode(store.get(key)) if isinstance(decode(store.get(key)), dict) else {}  # noqa: E731

    def named(item: dict) -> str:
        return text_of(item.get("name") or item.get("_label") or item.get("label") or "(unnamed)")

    def names(kind: str) -> list[str]:
        return list(dict.fromkeys(named(item) for item in by_type.get(kind, [])))

    lines: list[str] = []

    # --- Who they are ---------------------------------------------------------
    classes, subclasses = " / ".join(names("Class")), " / ".join(names("Subclass"))
    species = " / ".join(names("Species")) or text_of(values.get("race_display") or values.get("race"))
    level = number(values.get("level")) or len(by_type.get("Class Level", [])) or None
    headline = " ".join(part for part in (species, classes) if part)
    if subclasses:
        headline += f" ({subclasses})"
    if level:
        headline += f", level {int(level)}"
    extras = []
    background = " / ".join(names("Background")) or text_of(values.get("background"))
    characteristics = section("about").get("characteristics") or {}
    if background:
        extras.append(f"Background: {background}")
    alignment = text_of(characteristics.get("alignment") or values.get("alignment"))
    if alignment:
        extras.append(alignment)
    pronouns = text_of(section("character").get("pronouns"))
    if pronouns:
        extras.append(pronouns)
    if headline:
        lines.append(f"**{headline.strip()}**")
    if extras:
        lines.append(" · ".join(extras))

    # --- Combat numbers ---------------------------------------------------------
    hitpoints = section("hitpoints")
    hp_now = hitpoints.get("currentHP", current_max(values.get("hp"))[0])
    hp_max = values.get("hp_max", current_max(values.get("hp"))[1])
    temp = hitpoints.get("tempHP") or current_max(values.get("hp_temp"))[0]
    hp = f"{hp_now} / {hp_max}" if hp_max not in (None, "") else str(hp_now)
    if temp:
        hp += f" (+{temp} temp)"
    speed = f"{values.get('speed')} ft" if values.get("speed") not in (None, "") else ""
    other_speeds = [f"{kind} {values.get(f'speed_{kind}')} ft" for kind in ("fly", "swim", "climb", "burrow")
                    if number(values.get(f"speed_{kind}"))]
    if other_speeds:
        speed += f" ({', '.join(other_speeds)})"
    stats = [("AC", values.get("ac")), ("HP", hp), ("Speed", speed),
             ("Initiative", signed(values.get("initiative_bonus", 0))), ("Proficiency", signed(values.get("pb", ""))),
             ("Passive Perception", values.get("passive_wisdom"))]
    stats = [(name, value) for name, value in stats if value not in (None, "")]
    if stats:
        lines += ["", "| " + " | ".join(name for name, _ in stats) + " |", "|" + "---|" * len(stats),
                  "| " + " | ".join(cell(value) for _, value in stats) + " |"]

    status = []
    dice_now, dice_max = current_max(values.get("hit_dice"))
    die_sizes = sorted({f"d{item.get('dieSize')}" for item in by_type.get("Hit Dice", []) if item.get("dieSize")})
    if dice_max not in (None, "", 0):
        status.append(("Hit dice", f"{dice_now} / {dice_max}" + (f" ({', '.join(die_sizes)})" if die_sizes else "")))
    saves = section("hitpoints").get("deathSaves") or {}
    if isinstance(saves, dict) and (saves.get("successes") or saves.get("failures")):
        successes, failures = saves.get("successes", 0), saves.get("failures", 0)
        status.append(("Death saves", f"{successes} success{'' if successes == 1 else 'es'}, "
                                      f"{failures} failure{'' if failures == 1 else 's'}"))
    if section("inspiration").get("isInspired"):
        status.append(("Heroic Inspiration", "Yes"))
    active = [named(item) for item in by_type.get("Condition", []) + by_type.get("Effect", []) if item.get("_active")]
    if active:
        status.append(("Active conditions and effects", ", ".join(active)))
    exhaustion = max((number(item.get("value")) or 0 for item in by_type.get("Exhaustion", [])), default=0)
    if exhaustion:
        status.append(("Exhaustion", f"level {int(exhaustion)}"))
    if status:
        lines += [""] + [f"- **{name}:** {cell(value)}" for name, value in status]

    # --- Abilities and skills --------------------------------------------------
    if any(name in values for name in ABILITIES):
        lines += ["", "## Abilities", "", "| Ability | Score | Modifier | Save |", "|---|---|---|---|"]
        for name in ABILITIES:
            save = signed(values.get(f"{name}_save_bonus", ""))
            if number(values.get(f"{name}_save_prof")):
                save += " (proficient)"
            lines.append(f"| {name.capitalize()} | {cell(values.get(name, ''))} | "
                         f"{signed(values.get(f'{name}_mod', ''))} | {save} |")
    if any(f"{name}_bonus" in values for name in SKILLS):
        lines += ["", "## Skills", "", "| Skill | Bonus | |", "|---|---|---|"]
        for name, ability in SKILLS.items():
            prof = number(values.get(f"{name}_prof")) or 0
            mark = "expertise" if prof >= 2 else "proficient" if prof else ""
            title = name.replace("_", " ").title().replace(" Of ", " of ")
            lines.append(f"| {title} ({ability}) | {signed(values.get(f'{name}_bonus', ''))} | {mark} |")

    # --- Proficiencies, senses, languages, defences -------------------------------
    details = []
    proficiencies: dict[str, list[str]] = {}
    for item in by_type.get("Proficiency", []):
        category = text_of(item.get("category")) or "Other"
        if category in ("Skill", "Saving Throw"):
            continue  # shown in the tables above
        what = re.sub(r"^Subtype:\*?", "", text_of(item.get("proficiency")) or named(item)).strip()
        level_name = text_of(item.get("proficiencyLevel"))
        if level_name and level_name not in ("Proficient",):
            what += f" ({level_name.lower()})"
        proficiencies.setdefault(category, [])
        if what not in proficiencies[category]:
            proficiencies[category].append(what)
    for category in sorted(proficiencies):
        label = {"Weapon": "Weapons", "Armor": "Armor", "Tool": "Tools"}.get(category, category)
        details.append((label, ", ".join(proficiencies[category])))
    languages = sorted(set(names("Language")))
    if languages:
        details.append(("Languages", ", ".join(languages)))
    senses = list(dict.fromkeys(f"{named(item)} {flat_value(item)} ft" for item in by_type.get("Sense", [])
                                if number(flat_value(item))))
    if senses:
        details.append(("Senses", ", ".join(senses)))
    condition_ids = {item["_uid"] for item in by_type.get("Condition", [])}
    defences: dict[str, set[str]] = {}
    for item in by_type.get("Defense", []):
        if item.get("parentID") in condition_ids:
            continue  # only applies while a condition is on
        defences.setdefault(text_of(item.get("defense")) or "Defence", set()).add(text_of(item.get("damage")))
    for kind in sorted(defences):
        kinds = ", ".join(sorted(d for d in defences[kind] if d))
        if kinds:
            details.append((kind, kinds))
    masteries = sorted({text_of(item.get("name")) for item in by_type.get("Weapon Mastery", []) if item.get("active")})
    if masteries:
        details.append(("Weapon masteries", ", ".join(masteries)))
    if details:
        lines += ["", "## Proficiencies and senses", ""] + [f"- **{name}:** {value}" for name, value in details]

    # --- Attacks ------------------------------------------------------------------------
    spell_attack, save_dc = values.get("spell_attack_bonus"), values.get("spell_save_dc")

    def damage_of(attack: dict) -> str:
        parts = []
        for uid in decode(attack.get("childIDs")) or []:
            damage = integrants.get(uid)
            if not isinstance(damage, dict) or damage.get("type") != "Damage" or damage.get("_enabled") is False:
                continue
            damage = at_level(damage, integrants, level)
            terms = []
            count = number(damage.get("_diceCount"))
            if count and damage.get("diceSize"):
                terms.append(f"{int(count)}{damage['diceSize']}")
            if number(damage.get("_bonus")):
                terms.append(str(int(number(damage["_bonus"]))))
            ability = str(damage.get("ability") or "none")
            if ability.lower() == "auto":
                terms.append("modifier")
            elif ability.lower() != "none":
                terms.append(f"{ability} modifier")
            if terms:
                parts.append(f"{' + '.join(terms)} {text_of(damage.get('damageType'))}".strip())
        text = " + ".join(parts)
        repeat = number(attack.get("repeat"))
        if text and repeat and repeat > 1:
            text += f" (×{int(repeat)})"
        return text

    attacks = ordered(by_type.get("Attack", []), section("attacks").get("attackDisplayOrder"))
    if attacks:
        lines += ["", "## Attacks", "", "| Attack | Takes | Roll | Damage | Range |", "|---|---|---|---|---|"]
        for attack in attacks:
            attack = at_level(attack, integrants, level)
            how = decode(attack.get("attack")) or {}
            kind = text_of(how.get("type")) if isinstance(how, dict) else ""
            save = decode(attack.get("save")) or {}
            if attack.get("autoHit"):
                roll = "Hits automatically"
            elif isinstance(save, dict) and save.get("saveAbility"):
                roll = f"DC {save_dc} {text_of(save['saveAbility'])} save" if save_dc else f"{save['saveAbility']} save"
            elif kind == "Spell Attack":
                roll = f"{signed(spell_attack)} spell attack" if spell_attack not in (None, "") else "Spell attack"
            elif kind:
                ability = text_of(how.get("abilityBonus")) if isinstance(how, dict) else ""
                roll = f"{kind}{f', {ability}' if ability else ''}"
            else:
                roll = ""
            reach = text_of(attack.get("range") or attack.get("_reachText") or "")
            aoe = decode(attack.get("aoe")) or {}
            if isinstance(aoe, dict) and aoe.get("shape"):
                reach = f"{reach} ({text_of(aoe.get('size'))} {text_of(aoe.get('shape')).lower()})".strip()
            lines.append(f"| {cell(named(attack))} | {cell(attack.get('actionType', ''))} | {cell(roll)} | "
                         f"{cell(damage_of(attack))} | {cell(reach)} |")
        lines += ["", "Spell rolls are the sheet's own numbers. For weapons the sheet adds the attack bonus, "
                  "and features such as Martial Arts can change the damage shown here."]

    # --- Actions and resources ---------------------------------------------------------------
    def entry(title: str, note: str = "", description=None) -> None:
        lines.extend(["", f"**{title}**{note}"])
        text = text_of(description)
        if text:
            lines.extend([""] + quote(text))

    # The sheet adds generic entries (the standard combat actions) to every character; leave those out.
    actions = [item for item in by_type.get("Action", []) if not item["_uid"].startswith("combat-")]
    if actions:
        lines += ["", "## Actions"]
        action_orders = section("actions")
        for kind in ACTION_TYPES + ["Other"]:
            found = [a for a in actions
                     if (a.get("actionType") if a.get("actionType") in ACTION_TYPES else "Other") == kind]
            if not found:
                continue
            key = {"Action": "actionDisplayOrder", "Bonus Action": "bonusActionDisplayOrder",
                   "Reaction": "reactionDisplayOrder", "Free Action": "freeActionDisplayOrder"}.get(kind, "")
            lines += ["", f"### {kind}s" if kind != "Other" else "### Other actions"]
            for action in ordered(found, action_orders.get(key)):
                entry(named(action), description=action.get("description"))

    def with_modifiers(item: dict) -> dict:
        """The item with the sheet's level-based changes applied, such as the
        extra use of Second Wind a Fighter gains at level 4."""
        changes = [m for m in by_type.get("modifier", [])
                   if (decode(m.get("relations")) or {}).get(item["_uid"]) == "modifies"
                   and (number(m.get("level")) or 0) <= (level or 0)]
        item = json.loads(json.dumps(item))
        for change in sorted(changes, key=lambda m: number(m.get("level")) or 0):
            for path, value in (decode(change.get("modifications")) or {}).items():
                target, *rest = str(path).split(".")
                if not rest:
                    item[target] = value
                    continue
                node = item.setdefault(target, {})
                for key in rest[:-1]:
                    node = node.setdefault(key, {}) if isinstance(node, dict) else {}
                if isinstance(node, dict):
                    node[rest[-1]] = value
        return item

    resources = [with_modifiers(item) for item in by_type.get("Resource", [])]
    if resources:
        lines += ["", "## Resources", "", "| Resource | Left | Max | Recovers on |", "|---|---|---|---|"]
        for resource in ordered(resources, section("resources").get("resourceDisplayOrder")):
            formula = decode(resource.get("maxValueFormula")) or {}
            top = formula.get("flatValue") if isinstance(formula, dict) else None
            if top is None and isinstance(formula, dict) and formula.get("proficiency"):
                top = values.get("pb")  # uses equal to the proficiency bonus
            if top is None and isinstance(formula, dict) and formula.get("customFormula"):
                top = evaluate(formula["customFormula"], values)
                if top is None:
                    top = text_of(formula["customFormula"]).replace("@{", "").replace("}", "")
            recovery = decode(resource.get("recoveryRate")) or {}
            recovers = ", ".join(recovery) if isinstance(recovery, dict) else recovery
            lines.append(f"| {cell(named(resource))} | {cell(resource.get('value', ''))} | "
                         f"{cell(top if top is not None else '')} | {cell(recovers)} |")

    # --- Features -------------------------------------------------------------------------
    features = by_type.get("Features", []) + by_type.get("Feature", [])
    if features:
        feature_orders = section("features")
        sorted_features = ordered(features, *(feature_orders.get(key) for key in (
            "classFeatureDisplayOrder", "speciesTraitsDisplayOrder", "featsDisplayOrder", "otherDisplayOrder")))
        lines += ["", "## Features"]
        known = [group for group, _ in FEATURE_GROUPS]
        for group, title in FEATURE_GROUPS + [("", "Other features")]:
            found = [f for f in sorted_features
                     if (f.get("source") if f.get("source") in known else "") == group]
            if not found:
                continue
            lines += ["", f"### {title}"]
            for feature in found:
                entry(named(feature), description=feature.get("description"))

    # --- Inventory ---------------------------------------------------------------------------
    coins = [f"{values.get(key)} {label}" for key, label in COINS if number(values.get(key))]
    if not coins:
        coins = [f"{item.get('value')} {named(item)}" for item in by_type.get("Currency", [])
                 if number(item.get("value"))]
    attuned = {item.get("parentID") for item in by_type.get("Attunement", []) if item.get("_attuned")}
    items = ordered(by_type.get("Item", []), *(section("inventory").get(key) for key in (
        "equipmentDisplayOrder", "otherPossessionsDisplayOrder")))
    if items or coins:
        lines += ["", "## Inventory", ""]
        lines.append(f"**Money:** {', '.join(coins) if coins else 'none'}")
        carried = number(values.get("weighttotal"))
        if carried:
            lines.append(f"**Carried weight:** {carried:g} lb")
        for item in items:
            equip = decode(item.get("equipData")) or {}
            notes = []
            if number(item.get("quantity")) not in (None, 1):
                notes.append(f"×{item['quantity']}")
            if isinstance(equip, dict) and equip.get("equipped"):
                notes.append("equipped")
            if item["_uid"] in attuned:
                notes.append("attuned")
            if number(item.get("weight")):
                notes.append(f"{item['weight']} lb")
            if text_of(item.get("rarity")):
                notes.append(text_of(item["rarity"]).lower())
            entry(named(item), f" ({', '.join(str(n) for n in notes)})" if notes else "", item.get("description"))

    # --- Spells -------------------------------------------------------------------------------
    spells = by_type.get("Spell", [])
    casting = [f"{named(item)} ({text_of(item.get('ability'))})" for item in by_type.get("Spellcasting", [])
               if item.get("ability")]
    if spells or casting:
        lines += ["", "## Spells", ""]
        summary = []
        if casting:
            summary.append(f"**Spellcasting:** {', '.join(casting)}")
        if save_dc not in (None, ""):
            summary.append(f"**Spell save DC:** {save_dc}")
        if spell_attack not in (None, ""):
            summary.append(f"**Spell attack:** {signed(spell_attack)}")
        lines.append(" · ".join(summary))

        # Slots: totals come from the slot entries still in use, what is left from the sheet's counters.
        totals: dict[tuple[bool, int], float] = {}
        for slot in by_type.get("Spell Slot", []):
            if slot.get("overwrittenBy") or number(slot.get("spellLevel")) is None:
                continue
            key = (slot.get("_slotType") == "pact", int(number(slot["spellLevel"])))
            totals[key] = totals.get(key, 0) + (number(flat_value(slot)) or 0)
        slots = section("spellSlots")
        slot_text = []
        for (pact, slot_level), total in sorted(totals.items()):
            counters = decode(slots.get("currentPactByLevel" if pact else "currentByLevel")) or {}
            left = counters.get(SLOT_NAMES[slot_level]) if 0 < slot_level < len(SLOT_NAMES) else None
            label = f"{'pact ' if pact else ''}level {slot_level}"
            slot_text.append(f"{label}: {left if left is not None else '?'} of {total:g} left")
        if slot_text:
            lines.append(f"**Spell slots:** {'; '.join(slot_text)}")

        order_grid = decode(section("spells").get("displayOrder"))
        flat_order = [uid for row in (order_grid if isinstance(order_grid, list) else [])
                      for uid in (decode(row) or []) if isinstance(uid, str)]
        by_level: dict[int, list[dict]] = {}
        for spell in ordered(spells, flat_order):
            by_level.setdefault(int(number(spell.get("level")) or 0), []).append(spell)
        for spell_level in sorted(by_level):
            heading = SPELL_LEVELS[spell_level] if spell_level < len(SPELL_LEVELS) else f"Level {spell_level}"
            lines += ["", f"### {heading}"]
            for spell in by_level[spell_level]:
                tags = []
                if spell.get("alwaysPrepared"):
                    tags.append("always prepared")
                elif spell.get("_prepared"):
                    tags.append("prepared")
                elif spell_level:
                    tags.append("not prepared")
                for flag, label in (("concentration", "concentration"), ("ritual", "ritual")):
                    if spell.get(flag):
                        tags.append(label)
                if spell.get("school"):
                    tags.append(text_of(spell["school"]))
                info = [f"{label}: {text_of(spell.get(key))}" for label, key in
                        (("Casting time", "castingTime"), ("Range", "range"), ("Duration", "duration"))
                        if spell.get(key)]
                if components(spell):
                    info.append(f"Components: {components(spell)}")
                lines += ["", f"**{named(spell)}**" + (f" ({', '.join(tags)})" if tags else "")]
                if info:
                    lines += ["", " · ".join(info)]
                description = text_of(spell.get("description"))
                upcast = text_of(spell.get("upcastText"))
                if description or upcast:
                    lines += [""] + quote("\n\n".join(part for part in (description, upcast) if part))

    # --- About and notes ------------------------------------------------------------------------
    about = []
    looks = [(label, characteristics.get(key)) for label, key in (
        ("Age", "age"), ("Gender", "gender"), ("Height", "height"), ("Weight", "weight"), ("Size", "size"),
        ("Eyes", "eyeColor"), ("Hair", "hairColor"), ("Skin", "skinColor"), ("Faith", "faith"))]
    looks = [(label, text_of(value)) for label, value in looks if text_of(value)]
    if looks:
        about.append(" · ".join(f"**{label}:** {value}" for label, value in looks))
    about_items = section("about").get("aboutItems") or {}
    for item in sorted((v for v in about_items.values() if isinstance(v, dict)),
                       key=lambda v: (str(v.get("category", "")), v.get("arrayPosition", 0))):
        text = text_of(item.get("description"))
        if text:
            about += ["", f"**{text_of(item.get('name')) or text_of(item.get('category'))}**", ""] + quote(text)
    if about:
        lines += ["", "## About", ""] + about

    notes = section("notes").get("notes") or {}
    note_items = sorted((v for v in notes.values() if isinstance(v, dict)),
                        key=lambda v: (str(v.get("category", "")), v.get("arrayPosition", 0)))
    if note_items:
        lines += ["", "## Notes"]
        category = None
        for note in note_items:
            if note.get("category") != category:
                category = note.get("category")
                lines += ["", f"### {text_of(category) or 'Other'}"]
            entry(text_of(note.get("name")) or "(untitled)", description=note.get("description"))
    return lines


def render_value(value, depth: int = 0) -> list[str]:
    """A nested value as a Markdown list, skipping empty parts."""
    value = decode(value)
    indent = "  " * depth
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            item = decode(item)
            if item in (None, "", [], {}, False):
                continue
            label = re.sub(r"(?<!^)(?=[A-Z])", " ", str(key)).replace("_", " ").strip().capitalize()
            if isinstance(item, (dict, list)):
                nested = render_value(item, depth + 1)
                if nested:
                    lines += [f"{indent}- **{label}**"] + nested
            else:
                text = text_of(item).replace("\n", " ")
                lines.append(f"{indent}- **{label}**: {text}")
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, (dict, list)):
                lines += render_value(item, depth)
            elif item not in (None, ""):
                lines.append(f"{indent}- {text_of(item)}")
        return lines
    text = text_of(value)
    return [text] if text and depth == 0 else ([f"{indent}- {text}"] if text else [])


# --- Other sheets --------------------------------------------------------------

REPEATING = re.compile(r"^repeating_(.+?)_(-[A-Za-z0-9_-]{19})_(.+)$")


def describe_attributes(character: dict) -> list[str]:
    plain = []
    sections: dict[str, dict[str, dict[str, str]]] = {}
    for attribute in character.get("attributes", []):
        name = str(attribute.get("name", ""))
        match = REPEATING.match(name)
        if match:
            section, row, field = match.groups()
            sections.setdefault(section, {}).setdefault(row, {})[field] = attribute.get("current", "")
        elif not name.startswith("_reporder"):
            plain.append(attribute)
    lines = []
    if plain:
        lines += ["", "## Attributes", "", "| Attribute | Current | Max |", "|---|---|---|"]
        for attribute in sorted(plain, key=lambda a: str(a.get("name", "")).lower()):
            current, top = attribute.get("current", ""), attribute.get("max", "")
            if current in ("", None) and top in ("", None):
                continue
            lines.append(f"| {cell(attribute.get('name'))} | {cell(current)} | {cell(top)} |")
    for section in sorted(sections):
        lines += ["", f"## {section.replace('-', ' ').replace('_', ' ').capitalize()}"]
        for fields in sections[section].values():
            title = next((fields[k] for k in fields if "name" in k.lower() and fields[k]), "")
            lines += ["", f"**{cell(title)}**" if title else "**(entry)**"]
            lines += [f"- {field}: {cell(value)}" for field, value in sorted(fields.items())
                      if value not in ("", None) and value != title]
    return lines


# --- Writing files ------------------------------------------------------------


def character_markdown(character: dict, exported_at: str) -> str:
    lines = [f"# {str(character.get('name') or '').strip() or 'Unnamed character'}", ""]
    meta = []
    if character.get("controlledBy"):
        meta.append(f"Player: {', '.join(str(name).strip() for name in character['controlledBy'])}")
    if character.get("sheet"):
        meta.append(f"Sheet: {character['sheet']}")
    if exported_at:
        meta.append(f"Exported {exported_at}")
    if meta:
        lines += [" · ".join(meta), ""]
    store = beacon_store(character)
    body = describe_beacon(character, store) if store is not None else describe_attributes(character)
    if store is not None and not (character.get("computed") or {}).get("values"):
        body += ["", "*Worked-out values such as max HP and AC were not included. Set the game's Mod "
                 "Script Sandbox to 1.5 and export again to add them.*"]
    lines += body[1:] if body[:1] == [""] else body
    for field, title in (("bio", "Bio"), ("gmNotes", "GM notes")):
        text = text_of(character.get(field))
        if text:
            lines += ["", f"## {title}", ""] + quote(text)
    abilities = character.get("abilities") or []
    if abilities:
        lines += ["", "## Macros"]
        for ability in abilities:
            lines += ["", f"**{cell(ability.get('name'))}**", "", "```", str(ability.get("action", "")).strip(), "```"]
    return "\n".join(lines).strip() + "\n"


def readable_time(stamp: str) -> str:
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return stamp
    return moment.strftime("%Y-%m-%d %H:%M")


def save(characters: list[dict], exported_at: str, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    written = []
    for character in sorted(characters, key=lambda c: str(c.get("name", "")).lower()):
        name = file_name(str(character.get("name") or "Unnamed"), used)
        full = dict(character)
        store = beacon_store(character)
        if store is not None:
            # Save the 2024 sheet's data decoded, so the JSON file is readable.
            full["attributes"] = [
                {**a, "current": store} if a.get("name") == "store" else a for a in character.get("attributes", [])
            ]
        (out / f"{name}.json").write_text(json.dumps(full, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (out / f"{name}.md").write_text(character_markdown(character, exported_at), encoding="utf-8")
        written.append(out / f"{name}.md")
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "inputs", nargs="*", metavar="FILE",
        help="files holding the copied handout text (default: the clipboard; - for standard input)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, metavar="DIR",
                        help=f"folder to write the files to (default: {DEFAULT_OUT})")
    args = parser.parse_args()

    try:
        documents = []
        for source in args.inputs or ["clipboard"]:
            if source == "clipboard" and not args.inputs:
                text = read_clipboard()
            elif source == "-":
                text, source = sys.stdin.read(), "Standard input"
            else:
                try:
                    text = Path(source).read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    raise ExportError(f"Could not read {source}: {exc.strerror}") from None
            documents.append(parse_export(text, "The clipboard" if source == "clipboard" else source))
        characters = collect(documents)
    except ExportError as exc:
        print(exc, file=sys.stderr)
        return 1

    if not characters:
        print("The export has no characters in it.", file=sys.stderr)
        return 1
    exported_at = readable_time(str(documents[-1].get("exportedAt", "")))
    written = save(characters, exported_at, args.out)
    print(f"Saved {len(written)} character{'s' if len(written) != 1 else ''} to {args.out}:")
    for path in written:
        print(f"  {path.stem}  ({path.name} and {path.stem}.json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
