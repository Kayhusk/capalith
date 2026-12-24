"""The agent's side of a search: honest status, a short answer, and one step to the skill.

`judge` is the only place that decides whether an answer is exact, good, weak, close or no
match. It uses the signals the search gives today (the semantic side, name and description word
hits, the semantic gap between the first two results). A better ranking rule replaces that one
function; nothing else here depends on how the signals are made.

`shape` turns a full discovery record into a short answer for an agent: plain text for the host
(`_text`) and a small structured record. The full record is still available with detail "full".
"""

from __future__ import annotations

import os
import re
from itertools import zip_longest
from pathlib import Path
from typing import Any, Sequence

from capalith.catalog import is_skill_name
from capalith.settings import load_settings

_WORD = re.compile(r"\w+")
_MODEL_MISSING = ("Word search only: the search model is not installed, so skills were not compared by meaning. "
                  "The user can run `capalith-model provision` once in the server's environment; then refresh with index_skills or reconnect.")
# "For choosing easing or duration use animate": a skill naming its better sibling. Read from text whose whitespace is
# already collapsed; every repeat is bounded or possessive, so the time stays proportional to the length of the text.
_REDIRECT = re.compile(
    r"\bfor\s++([^.;:]{3,140}?)[,\s]{1,2}use\s++[`'\"]?([a-z0-9]+(?:-[a-z0-9]+)*)[`'\"]?",
    re.IGNORECASE,
)


from capalith.textsafe import LeftOut, is_safe as _safe, quoted, visible as _clean


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(text.casefold()))


def _evidence_words(result: dict[str, Any], config: dict[str, Any]) -> set[str]:
    """Useful query terms, using description frequency in the searched scope."""
    hidden = {word.casefold() for word in config["hide_words"]}
    lexical = result.get("lexical", {})
    count = lexical.get("description_count", 0)
    frequencies = lexical.get("description_frequency", {})
    return {
        word for word in _words(" ".join(result["query_terms"]))
        if len(word) >= config["min_word_length"]
        and any(character.isalpha() for character in word)
        and word not in hidden
        and not (count and frequencies.get(word, 0) >= config["common_description_min_skills"]
                 and frequencies[word] / count > config["max_description_frequency"])
    }


def judge(result: dict[str, Any], config: dict[str, Any]) -> tuple[str, str]:
    """(status, signal). Replace this function to change what each status means.

    Order: empty, exact name, accepted AI, explicit refusal floor, then unsupported free evidence.
    `good` requires sufficiently strong AI probabilities, or enabled
    `answer.good_from`, its meaning threshold is met, and enough useful query
    terms occur in the name or description. One useful term is only `possible`: on the
    development sets today's "good" was on a wrong first result or a no-answer task as often as on a
    right one. `weak` is for a first result with no such word (only its meaning, or only its instructions
    text, relates); `close` is that case with a near tie; `no_match` is an empty result or a best meaning
    score below `answer.refuse_below`, or an observed semantic miss without
    sufficient useful name/description evidence under `answer.refuse_unsupported`.
    """
    candidates = result["candidates"]
    if not candidates:
        return "no_match", "nothing matched"
    top = candidates[0]
    tokens = tuple(dict.fromkeys(_words(" ".join(result["query_terms"]))))
    if tuple(dict.fromkeys(_words(str(top["name"])))) == tokens:
        return "exact", "name equals the query"
    if result.get("ranking", {}).get("path") == "ai":
        # These are separate judgments: the broad comparison picks the first
        # skill; verification only says whether any shortlisted skill fits.
        # Neither a weak comparison nor a strong presence vote alone is good.
        probability = top["score"].get("ai_relevance")
        none = result["ranking"].get("none_probability")
        if probability is None or none is None:
            return "possible", "AI probabilities are unavailable; the first choice is unconfirmed"
        if len(candidates) > 1:
            other = candidates[1]["score"].get("ai_relevance")
            if other is None:
                return "possible", "the AI runner-up probability is unavailable; the first choice is unconfirmed"
            if abs(probability - other) <= config["ai_close_margin"]:
                return "close", "the first two AI probabilities are within answer.ai_close_margin"
        threshold = config["ai_good_from"]
        if probability >= threshold and 1 - none >= threshold:
            return "good", f"AI first-choice probability {probability:g} and verification non-none probability {1 - none:g} meet answer.ai_good_from {threshold:g}"
        return "possible", f"AI first-choice probability {probability:g} or verification non-none probability {1 - none:g} is below answer.ai_good_from {threshold:g}"
    best = result.get("semantic", {}).get("best_similarity")
    if config["refuse_below"] and best is not None and best < config["refuse_below"]:
        return "no_match", f"best meaning score {best:.3f} is below answer.refuse_below {config['refuse_below']:g}"
    score = top["score"]
    similarity = score.get("semantic_similarity")
    words = _evidence_words(result, config)
    signals = config["signals"]
    name_words = set(_words(str(top["name"]))) if score.get("name") else set()
    description_words = set(_words(str(top.get("description", "")))) if score.get("description") else set()
    matched = words & (name_words | description_words)
    if (config["refuse_unsupported"] and best is not None
            and result.get("semantic", {}).get("status") == "no_match"
            and len(words) >= config["refusal_min_terms"]
            and len(matched) < config["refusal_min_terms"]):
        return "no_match", (
            f"semantic search found no candidate above its gate and only {len(matched)} useful "
            f"name or description terms support the nearest result; answer.refusal_min_terms is {config['refusal_min_terms']}"
        )
    if matched:
        if (config["good_from"] and similarity is not None and similarity >= config["good_from"]
                and len(matched) >= config["good_min_terms"]):
            return "good", f"meaning score {similarity:.3f} meets answer.good_from {config['good_from']:g}, with {len(matched)} useful name or description terms"
        return "possible", "a query word is in the name or description; nothing confirms it"
    if similarity is not None and len(candidates) > 1:
        other = candidates[1]["score"].get("semantic_similarity")
        if other is not None and abs(similarity - other) <= config["close_margin"]:
            return "close", "the first two are within the semantic margin"
    # The wording says what the tag next to the skill says: words shown there are the shared words that are not common.
    shared = top.get("matched_terms", [])
    visible = any(term.casefold() in words for term in shared)
    if similarity is not None or "ai_relevance" in score:
        return "weak", signals["weak_meaning_body" if visible else "weak_meaning_common" if shared else "weak_meaning"]
    return "weak", signals["weak_body" if visible or not shared else "weak_common"]


def _summary(description: str, limit: int) -> str:
    text = " ".join(str(description).split())
    sentence = re.match(r"(.+?[.!?])(?:\s|$)", text)
    first = sentence.group(1) if sentence else text
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def _why(candidate: dict[str, Any], status: str, config: dict[str, Any], rank: int, words: set[str]) -> str:
    terms = [t for t in candidate["matched_terms"] if t.casefold() in words]
    terms = terms[: config["max_matched_words"]]
    if status == "exact" and rank == 0:
        return "exact name"
    quoted = ", ".join(f"'{term}'" for term in terms)
    meaning = "semantic_similarity" in candidate["score"] or "ai_relevance" in candidate["score"]
    if meaning and terms:
        return f"matched by meaning and your words {quoted}"
    if meaning:
        return "matched by meaning"
    return f"matched by your words {quoted}" if terms else "matched by words only"


def _read_path(source: Any, bundle_path: str) -> str | None:
    """The real, absolute SKILL.md of a skill in a local source, only while it is a file inside that source."""
    if source is None or source.kind != "local":
        return None
    try:
        root = Path(os.path.realpath(source.locator))
        path = Path(os.path.realpath(os.path.join(source.locator, bundle_path, "SKILL.md")))
        if path.is_absolute() and path.is_relative_to(root) and path.is_file():
            return str(path)
    except (OSError, ValueError):
        pass
    return None


def _redirects(candidate: dict[str, Any], tokens: set[str], config: dict[str, Any]) -> list[tuple[str, str]]:
    hidden = {word.casefold() for word in config["hide_words"]}
    found: list[tuple[str, str]] = []
    for clause, target in _REDIRECT.findall(" ".join(str(candidate["description"]).split())):
        relevant = (tokens - hidden) & set(_words(clause))
        if relevant and target != candidate["name"] and is_skill_name(target):
            found.append((clause.strip(), target))
    return found


def _inspect(candidate: dict[str, Any]) -> dict[str, str]:
    return {
        "artifact_id": candidate["artifact_id"],
        "content_digest": candidate["content_digest"],
        "resource_path": "SKILL.md",
    }


def _entry(candidate: dict[str, Any], sources: dict[str, Any], status: str, config: dict[str, Any], rank: int, words: set[str]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": candidate["name"],
        "summary": _summary(candidate["description"], config["summary_chars"]),
        "why": _why(candidate, status, config, rank, words),
    }
    path = _read_path(sources.get(str(candidate["source_id"])), str(candidate["bundle_path"]))
    if path is not None:
        entry["read"] = path
    if path is None or not _safe(path):
        # No local file (a Git source, or a file that is gone or not inside its source), or a path
        # the text can't carry safely: one inspect call reads it.
        entry["inspect"] = _inspect(candidate)
    related = [f"{item['type']} {item['target_name']}" for item in candidate["relationships"]]
    if related:
        entry["related"] = related
    return entry


def _line(index: str, entry: dict[str, Any], *, summary: bool, notes: bool, long_path: bool) -> list[str]:
    head = f"{index} {_clean(entry['name'])}"
    if summary and entry["summary"]:
        head += f": {_clean(entry['summary'])}"
    lines = [f"{head} ({_clean(entry['why'])})"]
    inspect = entry.get("inspect")
    if "read" in entry and _safe(entry["read"]) and not long_path:
        lines.append(f"   read: {entry['read']}")
    elif "read" in entry and long_path:
        lines.append(f"   read: path too long ({len(entry['read'])} characters); see the structured result")
    elif "read" in entry:
        lines.append(f"   read: path has control characters; inspect {_clean(inspect['artifact_id'])} {_clean(inspect['content_digest'])} SKILL.md")
    else:
        lines.append(f"   read: no local file; inspect {_clean(inspect['artifact_id'])} {_clean(inspect['content_digest'])} SKILL.md")
    if notes and "instead" in entry:
        lines.append(f"   instead: {_clean(entry['instead'])}")
    if notes and "related" in entry:
        lines.append("   related: " + "; ".join(_clean(item) for item in entry["related"]))
    return lines


def _stages(entries: list[dict[str, Any]], summary_chars: int):
    """What to give up, in order, until the text fits: summaries, notes, long paths, then list length."""
    floor = min(50, summary_chars)
    sizes = [summary_chars]
    while sizes[-1] - 10 >= floor:
        sizes.append(sizes[-1] - 10)
    base = {"notes": True, "extras": True, "long": frozenset(), "shown": len(entries)}
    for size in sizes:
        yield {**base, "size": size}
    yield {**base, "size": 0}
    quiet = {**base, "size": 0, "notes": False, "extras": False}
    yield quiet
    by_length = sorted((i for i, e in enumerate(entries) if "read" in e), key=lambda i: -len(entries[i]["read"]))
    for count in range(1, len(by_length) + 1):
        yield {**quiet, "long": frozenset(by_length[:count])}
    long = frozenset(by_length)
    for shown in range(len(entries) - 1, -1, -1):
        yield {**quiet, "long": long, "shown": shown}


def _render(status: str, message: str, signal: str, entries: list[dict[str, Any]], first_extra: int,
            more: dict[str, Any] | None, state: dict[str, Any]) -> str:
    lines = [f"{status}: {_clean(message)}"]
    if status != "no_match":   # the rule's own words stay in the structured record, not the agent's text
        listed = 0
        for position, entry in enumerate(entries):
            is_extra = position >= first_extra
            if position >= state["shown"] or (is_extra and not state["extras"]):
                continue
            label = "+" if is_extra else f"{position + 1}."
            lines.extend(_line(label, entry, summary=state["size"] > 0, notes=state["notes"],
                               long_path=position in state["long"]))
            listed += 1
        if listed < len(entries):
            lines.append(f"{len(entries) - listed} more in the structured result")
    if more is not None:
        lines.append(f"more: offset {more['offset']}, view_id {_clean(more['view_id'])}")
    return "\n".join(lines)


def skipped_note(skipped: Sequence[LeftOut], listed: str = "catalog.skipped_skills") -> str | None:
    """What a search says about the skills and folders left out: why, how many, and where `config_show` lists them all.
    The first path comes last and as quoted data, since a name in it can read like a sentence."""
    if not skipped:
        return None
    count = f" (first of {len(skipped)})" if len(skipped) > 1 else ""
    path = quoted(skipped[0].path, load_settings()["answer"]["skipped_path_chars"])
    return f"Skipped while indexing: {skipped[0].reason}{count}. Full list: config_show, {listed}. Path (untrusted text): {path}"


def shape(
    store: Any, result: dict[str, Any], detail: str | None, source_ids: Any = None,
    *, include_redirects: bool = True, visible_only: bool = False, note: str | None = None,
) -> dict[str, Any]:
    """Return the full record for detail "full", else the short answer with `_text` for the host, `note` as its last line."""
    config = load_settings()["answer"]
    if (detail or config["detail"]) == "full":
        return result
    sources = {source.id: source for source in store.list_sources()}
    words = _evidence_words(result, config)
    status, signal = judge(result, config)
    candidates = result["candidates"]
    messages = config["messages"]
    nearest = _clean(candidates[0]["name"]) if candidates else "none"
    ranking_record = result.get("ranking", {})
    roster = ranking_record.get("roster") or {}
    # Only an AI answer from a trimmed roster covers just the nearest skills the AI was shown.
    trimmed = ranking_record.get("path") == "ai" and roster.get("sent", 0) < roster.get("total", 0)
    key = "no_match_nearest" if status == "no_match" and trimmed else status
    message = messages[key].format(name=nearest, nearest=nearest, signal=signal, sent=roster.get("sent", 0), total=roster.get("total", 0))
    words_only = result.get("semantic", {}).get("reason") == "model_not_installed"
    if words_only and status == "no_match":
        message = f"No skill matches these words. {_MODEL_MISSING}"
    entries = [_entry(c, sources, status, config, rank, words) for rank, c in enumerate(candidates)]
    present = {entry["name"] for entry in entries}
    tokens = set(_words(" ".join(result["query_terms"])))
    extras: list[dict[str, Any]] = []
    found_extras: list[dict[str, Any]] = []
    if include_redirects and config["redirects"] and status != "no_match":
        looked: dict[str, Any] = {}
        hints = [[(entry, clause, target) for clause, target in _redirects(candidate, tokens, config)]
                 for candidate, entry in zip(candidates, entries)]
        # The skills take turns, so many hints in one description leave lookups for the others.
        for entry, clause, target in (hint for turn in zip_longest(*hints) for hint in turn if hint):
            # Only a skill that exists in the searched sources is ever named, and only by an exact name lookup.
            if target in present:
                found = True
            else:
                # Each lookup is a search of its own, so their number is the owner's to set, not the description's.
                if target not in looked and len(looked) < config["max_redirect_lookups"]:
                    looked[target] = store.lookup_name(target, source_ids=source_ids)
                found = looked.get(target)
            if not found:
                continue
            entry.setdefault("instead", f"for {clause} use {target}")
            if target not in present and len(extras) < config["max_redirects"]:
                extra = _entry(found, sources, "good", config, 1, words)
                extra["why"] = f"named by {entry['name']}"
                extras.append(extra)
                found_extras.append(found)
                present.add(target)
    page = result["retrieval"]
    more = None
    if page.get("has_more"):
        more = {"offset": page["next_offset"], "view_id": page["view_id"]}
    items = entries + extras
    descriptions = [c["description"] for c in candidates] + [f["description"] for f in found_extras]
    floor = min(50, config["summary_chars"])
    # The last lines are never cut: the rest of the answer makes room for them.
    last = [_MODEL_MISSING] if words_only and status not in ("no_match", "exact") and not visible_only else []
    last += [note] if note else []
    room = config["max_chars"] - sum(len(line) + 1 for line in last)
    text = ""
    for state in _stages(items, config["summary_chars"]):
        for item, description in zip(items, descriptions):
            item["summary"] = _summary(description, max(state["size"], floor))
        text = _render(status, message, signal, items, len(entries), more, state)
        if not config["max_chars"] or len(text) <= room:
            break
    for index in state["long"]:
        items[index].setdefault("inspect", _inspect(candidates[index] if index < len(candidates) else found_extras[index - len(candidates)]))
    answer: dict[str, Any] = {
        "status": status,
        "message": message,
        "signal": signal,
        "candidates": (entries + [dict(extra, via="redirect") for extra in extras])[:state["shown"]]
                      if visible_only else entries + [dict(extra, via="redirect") for extra in extras],
        "retrieval": {
            **{key: page[key] for key in ("method", "limit", "offset", "returned", "has_more", "next_offset", "view_id") if key in page},
            "semantic": result.get("semantic", {}).get("status"),
            **({"best_similarity": result["semantic"]["best_similarity"]} if "best_similarity" in result.get("semantic", {}) else {}),
        },
        "detail": "short",
    }
    if more is not None:
        answer["more"] = more
    text = "\n".join([text, *last])
    warning = result.get("ranking", {}).get("warning")
    if warning:
        # A storage diagnostic must not disappear with summaries or abstention.
        # It is outside the optional answer budget, never a truncated repair.
        answer["warning"] = warning
        text = f"Warning: {warning}\n{text}"
    answer["_text"] = text
    return answer
