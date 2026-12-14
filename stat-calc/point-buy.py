"""
D&D 5e "Low Start" Point Buy Calculator
----------------------------------------
Variant point-buy system: stats start at 4 (instead of 8), letting players
dump a stat low for roleplay/mechanical reasons. Budgets:

  - 76 points, stats capped at 16
  - 76 points, stats capped at 17
  - 100 points, stats capped at 18

Cost to raise a stat is tiered (cost per +1 step, cumulative from 4):
   4  -> 10 : 1 point per step
   10 -> 14 : 2 points per step
   14 -> 16 : 3 points per step
   16 -> 18 : 4 points per step (17-cap and 18-cap modes only)

This file is written plainly on purpose (flat functions, simple dicts, no
classes/decorators) so the logic ports 1:1 to Google Apps Script later.
"""

STAT_NAMES = ["STR", "DEX", "CON", "INT", "WIS", "CHA"]

# Cumulative point cost to reach each score, starting from a base of 4 (cost 0).
# This is the same lookup table idea as the Excel VLOOKUP.
COST_TABLE = {
    4: 0,
    5: 1,
    6: 2,
    7: 3,
    8: 4,
    9: 5,
    10: 6,
    11: 8,
    12: 10,
    13: 12,
    14: 14,
    15: 17,
    16: 20,
    17: 24,
    18: 28,
}

MODES = {
    "16": {"cap": 16, "budget": 76, "label": "16-cap / 76 points"},
    "17": {"cap": 17, "budget": 76, "label": "17-cap / 76 points"},
    "18": {"cap": 18, "budget": 100, "label": "18-cap / 100 points"},
}


def cost_for_score(score):
    """Look up the cumulative cost to raise a stat from 4 to `score`."""
    if score not in COST_TABLE:
        raise ValueError("Score must be an integer between 4 and 18, got %r" % (score,))
    return COST_TABLE[score]


def total_cost(scores):
    """scores: dict of stat name -> score. Returns the summed point cost."""
    return sum(cost_for_score(v) for v in scores.values())


def validate_array(scores, mode):
    """
    Check a full stat array against a mode's cap/budget.
    Returns (is_valid, spent, remaining, errors[list of str]).
    """
    cfg = MODES[mode]
    errors = []

    for name, score in scores.items():
        if score < 4 or score > cfg["cap"]:
            errors.append("%s = %d is outside the allowed range (4-%d)" % (name, score, cfg["cap"]))
        elif score not in COST_TABLE:
            errors.append("%s = %d is not a whole score in the cost table" % (name, score))

    if errors:
        return False, None, None, errors

    spent = total_cost(scores)
    remaining = cfg["budget"] - spent
    if remaining < 0:
        errors.append("Over budget by %d points (spent %d / %d)" % (-remaining, spent, cfg["budget"]))

    return (len(errors) == 0), spent, remaining, errors


def print_table(scores, mode):
    cfg = MODES[mode]
    spent = total_cost(scores)
    remaining = cfg["budget"] - spent

    print("\nMode: %s" % cfg["label"])
    print("-" * 34)
    print("%-5s %-6s %-6s" % ("STAT", "SCORE", "COST"))
    for name in STAT_NAMES:
        score = scores[name]
        print("%-5s %-6d %-6d" % (name, score, cost_for_score(score)))
    print("-" * 34)
    status = "OVER BUDGET" if remaining < 0 else "remaining"
    print("Spent: %d / %d   (%s: %d)" % (spent, cfg["budget"], status, remaining))


def choose_mode():
    while True:
        choice = input(
            "Choose mode - [1] 16-cap / 76 points  [2] 17-cap / 76 points  [3] 18-cap / 100 points: "
        ).strip()
        if choice == "1":
            return "16"
        if choice == "2":
            return "17"
        if choice == "3":
            return "18"
        print("Please enter 1, 2, or 3.")


def interactive_session():
    print("D&D 5e Low-Start Point Buy Calculator")
    mode = choose_mode()
    cfg = MODES[mode]
    scores = dict((name, 4) for name in STAT_NAMES)

    print("\nAll stats start at 4. Type e.g. 'STR 16' to set a stat, 'done' to finish, 'quit' to exit.")

    while True:
        print_table(scores, mode)
        raw = input("\n> ").strip()
        if not raw:
            continue
        if raw.lower() in ("done", "d"):
            break
        if raw.lower() in ("quit", "q", "exit"):
            return

        parts = raw.split()
        if len(parts) != 2:
            print("Format: <STAT> <value>, e.g. 'DEX 14'")
            continue

        stat, value_str = parts[0].upper(), parts[1]
        if stat not in STAT_NAMES:
            print("Unknown stat '%s'. Choose from: %s" % (stat, ", ".join(STAT_NAMES)))
            continue

        try:
            value = int(value_str)
        except ValueError:
            print("'%s' is not a whole number." % value_str)
            continue

        if value < 4 or value > cfg["cap"]:
            print("%s must be between 4 and %d in this mode." % (stat, cfg["cap"]))
            continue
        if value not in COST_TABLE:
            print("Score must be a whole number 4-%d." % cfg["cap"])
            continue

        old = scores[stat]
        scores[stat] = value
        is_valid, spent, remaining, errors = validate_array(scores, mode)
        if remaining is not None and remaining < 0:
            print("That would put you over budget (spent %d / %d). Reverting." % (spent, cfg["budget"]))
            scores[stat] = old

    is_valid, spent, remaining, errors = validate_array(scores, mode)
    print("\nFinal array:")
    print_table(scores, mode)
    if is_valid:
        print("Valid array!")
    else:
        print("Invalid array:")
        for e in errors:
            print(" - " + e)


def _self_test():
    """Sanity-check the cost table against known example arrays (76-point mode)."""
    examples = [
        {"STR": 16, "DEX": 16, "CON": 16, "INT": 10, "WIS": 10, "CHA": 8},
        {"STR": 10, "DEX": 14, "CON": 16, "INT": 10, "WIS": 12, "CHA": 16},
        {"STR": 16, "DEX": 14, "CON": 16, "INT": 12, "WIS": 10, "CHA": 10},
    ]
    for i, ex in enumerate(examples, 1):
        cost = total_cost(ex)
        status = "OK" if cost == 76 else "MISMATCH"
        print("Example %d: total cost = %d (expected 76) -- %s" % (i, cost, status))


if __name__ == "__main__":
    import sys

    if "--test" in sys.argv:
        _self_test()
    else:
        interactive_session()
