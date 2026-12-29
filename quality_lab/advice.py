from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import defaultdict
from math import comb
from statistics import median

from .features import _finite_number
from .prediction import Sample

MIN_GROUP = 5
PARAMETERS = ("grind", "dose", "temperature")
BLOCKED = {"deleted", "excluded", "stale", "issues", "unknown_profile", "maintenance", "unknown_time", "incomplete"}
PREPARATION = {"spray", "channeling", "uneven"}
INTERRUPTIONS = ("error", "disconnected", "stoppingBackstop")


def _text(value) -> str:
    return str(value).strip() if type(value) in (str, float, int) else ""


def _positive(value) -> float | None:
    number = _finite_number(value)
    return number if number and number > 0 else None


def _dial(value: str) -> str:
    if re.fullmatch(r"[0-9]+[.,，][0-9]+", value):
        return value.replace(",", ".").replace("，", ".").rstrip("0").rstrip(".")
    return value


def dial_details(row: sqlite3.Row) -> dict:
    dial = row["dial"]
    inferred = bool(dial and not row["setting"] and not json.loads(row["review_json"] or "{}").get("grind_setting"))
    return {"setting": _dial(dial.strip()) if dial else None, "inferred_grind": inferred}


def imported_setting(value) -> str | None:
    setting = _text(value)
    numeric = unicodedata.normalize("NFKC", setting)
    if not setting or re.fullmatch(r"[+-]?(?:0+(?:[.,]0*)?|[.,]0+)", numeric):
        return None
    return setting


def with_linked_batch(review: dict, batch: str | None, grinder: str | None, setting: str | None) -> dict:
    if not batch:
        return review
    defaults = {"coffee_batch": batch, "grinder": grinder, "grind_setting": setting}
    return {**{key: value for key, value in defaults.items() if value}, **review}


def recorded_dose(manual, annotation, target) -> tuple[float | None, str | None]:
    if dose := _positive(manual):
        return dose, "manual"
    if dose := _positive(annotation):
        return dose, "target" if dose == target else "annotation"
    return None, None


def _setup(workflow: dict, review: dict, weight: float | None, annotated_dose: float | None) -> tuple[dict, dict]:
    context = workflow.get("context")
    context = context if isinstance(context, dict) else {}
    profile = workflow.get("profile")
    profile = profile if isinstance(profile, dict) else {}
    steps = profile.get("steps")
    steps = steps if isinstance(steps, list) else []
    temperatures = [_positive(step.get("temperature")) if isinstance(step, dict) else None for step in steps]
    start = temperatures[0] if temperatures and all(temperatures) else None
    shape = []
    if start:
        shape = [dict(step, temperature=round(temp - start, 4)) for temp, step in zip(temperatures, steps)]
    grind = _text(review.get("grind_setting", imported_setting(context.get("grinderSetting"))))
    target = _positive(context.get("targetDoseWeight"))
    dose, source = recorded_dose(review.get("dose_g"), annotated_dose, target)
    setup = {
        "batch": _text(review.get("coffee_batch") or context.get("beanBatchId") or context.get("coffeeName")),
        "grinder": _text(review.get("grinder") or context.get("grinderModel") or context.get("grinderId")),
        "grind": grind, "temperature": start, "temperatures": temperatures if start else [],
        "dose": dose or target,
        "dose_source": source or "target",
        "yield_g": _positive(review.get("yield_g", weight)),
        "yield_source": "manual" if "yield_g" in review else "annotation",
        "target_yield": _positive(context.get("targetYield")),
    }
    fixed = {
        "batch": setup["batch"], "grinder": setup["grinder"], "dose_source": setup["dose_source"],
        "machine": workflow.get("machine"), "shape": shape,
        "profile": {k: v for k, v in profile.items() if k not in ("author", "notes", "steps")},
        "context": {k: context.get(k) for k in ("beanBatchId", "coffeeName", "coffeeRoaster", "grinderId",
                    "grinderModel", "grinderRpm", "grinderBurrs", "targetYield", "targetWaterVolume", "finalBeverageType")},
    }
    return setup, fixed


def _yield_tolerance(target: float) -> float:
    return max(1.0, target * 0.05)


def _yield_off(setup: dict) -> bool:
    target = setup["target_yield"]
    return abs(setup["yield_g"] - target) > _yield_tolerance(target)


def _priorities(observations: list, setup: dict) -> str | None:
    if PREPARATION.intersection(observations):
        return "preparation"
    if not setup["yield_g"] or not setup["target_yield"]:
        return "missing"
    if _yield_off(setup):
        return "yield"
    fast = "fast" in observations
    slow = "slow" in observations or "stalled" in observations
    if fast and slow:
        return "conflict"
    if fast:
        return "finer"
    if slow:
        return "coarser"
    return None


def _groups(db: sqlite3.Connection, samples: list[Sample], current: dict, fixed: dict) -> dict:
    current = dict(current, grind=_dial(current["grind"]))
    by_id = {sample.revision_id: sample for sample in samples}
    rows = db.execute(
        """SELECT r.id, json_extract(r.canonical_json, '$.workflow') AS workflow,
                  json_extract(r.canonical_json, '$.stopReason') AS stop_reason, s.review_json, s.actual_yield,
                  s.linked_batch, s.mill, s.dial, s.actual_dose_weight
           FROM json_each(?) ids JOIN source_shot_revisions r ON r.id = ids.value
           JOIN lab_shots s ON s.current_revision_id = r.id""",
        (json.dumps(list(by_id)),),
    )
    groups = defaultdict(list)
    dial_names = {}
    for row in rows:
        if row["stop_reason"] in INTERRUPTIONS:
            continue
        review = with_linked_batch(json.loads(row["review_json"]), row["linked_batch"], row["mill"], row["dial"])
        setup, controls = _setup(json.loads(row["workflow"]), review, row["actual_yield"], row["actual_dose_weight"])
        if controls != fixed or not all(setup[key] for key in PARAMETERS):
            continue
        if not setup["yield_g"] or _yield_off(setup) or PREPARATION.intersection(review.get("observations", [])):
            continue
        dial = setup["grind"]
        setup["grind"] = _dial(dial)
        changed = [key for key in PARAMETERS if setup[key] != current[key]]
        if not changed:
            groups[None].append(by_id[row["id"]])
        elif len(changed) == 1:
            key = changed[0]
            if key == "dose" and abs(setup[key] - current[key]) > 0.5:
                continue
            if key == "temperature" and abs(setup[key] - current[key]) > 1:
                continue
            value = dial_names.setdefault(setup[key], dial) if key == "grind" else setup[key]
            groups[(key, value)].append(by_id[row["id"]])
    return groups


def _summary(group: list[Sample]) -> dict:
    return {"count": len(group), "median": median(item.rating for item in group) if group else None}


def _period(group: list[Sample]) -> tuple:
    dates = [item.extracted_at for item in group]
    return min(dates), max(dates)


def _passes_comparison(control: list[Sample], group: list[Sample], candidates: int) -> bool:
    ratings = [item.rating for item in control + group]
    middle = median(ratings)
    above = sum(value > middle for value in ratings)
    below = sum(value < middle for value in ratings)
    include_ties = below > above
    high = len(ratings) - below if include_ties else above
    observed = sum(item.rating > middle or (include_ties and item.rating == middle) for item in group)
    low = len(ratings) - high
    size = len(group)
    total = comb(len(ratings), size)
    tail = 0
    for count in range(observed, min(size, high) + 1):
        tail += comb(high, count) * comb(low, size - count)
        if tail * 20 * candidates > total:
            return False
    return True


def suggest(db: sqlite3.Connection, shot: dict, review: dict, weight: float | None,
            status: str, samples: list[Sample]) -> dict:
    if status in BLOCKED:
        return {"status": status}
    workflow = shot["workflow"]
    if workflow["profile"].get("beverage_type", "espresso") != "espresso":
        return {"status": "unsupported"}
    if shot.get("stopReason") in INTERRUPTIONS:
        return {"status": "interrupted"}
    annotations = shot.get("annotations")
    dose = annotations.get("actualDoseWeight") if isinstance(annotations, dict) else None
    current, fixed = _setup(workflow, review, weight, dose)
    result = {"current": current, "minimum": MIN_GROUP,
              "missing": [key for key in ("batch", "grinder", *PARAMETERS, "target_yield", "yield_g") if not current[key]]}
    priority = _priorities(review.get("observations", []), current)
    if priority == "yield":
        result["yield_tolerance"] = _yield_tolerance(current["target_yield"])
    if priority or result["missing"]:
        return dict(result, status=priority or "missing")

    groups = _groups(db, samples, current, fixed)
    control = groups.pop(None, [])
    result["control"] = _summary(control)
    groups = {key: group for key, group in groups.items() if len(group) >= MIN_GROUP}
    if len(control) < MIN_GROUP or not groups:
        return dict(result, status="collecting")
    start, end = _period(control)
    overlapping = {}
    for key, group in groups.items():
        first, last = _period(group)
        if first <= end and start <= last:
            overlapping[key] = group
    if not overlapping:
        return dict(result, status="separated")
    result["candidates"] = len(overlapping)
    passing = {key: group for key, group in overlapping.items()
               if median(item.rating for item in group) - result["control"]["median"] >= 1
               and _passes_comparison(control, group, len(overlapping))}
    if not passing:
        return dict(result, status="hold")
    (parameter, value), group = max(passing.items(), key=lambda pair: (
        median(item.rating for item in pair[1]), len(pair[1]), max(item.extracted_at for item in pair[1])))
    alternative = _summary(group)
    reference = max(group, key=lambda item: (-abs(item.rating - alternative["median"]), item.extracted_at, item.shot_id))
    return dict(result, status="trial", parameter=parameter, suggested=value, alternative=alternative,
                reference={"source_shot_id": reference.shot_id, "shot_timestamp": reference.shot_timestamp,
                           "rating": reference.rating})
