"""Topic-based rule selection for companion characters. Pure logic, no I/O.

Characters with many business rules (up to 40) waste prompt tokens sending rules for unrelated
topics on every turn. Each rule carries topic tags or "always", and edited/untagged rules safely
default to "always" so nothing is silently dropped.
"""

ALWAYS = "always"


def tags_for(rule: str, rule_tags: list[dict]) -> list[str]:
    """The saved tags for this exact rule text; ["always"] when it has none (new or edited since tagging).
    Example: tags_for("Be kind.", [{"rule": "Be kind.", "tags": ["always"]}]) -> ["always"];
    tags_for("New rule", []) -> ["always"]."""
    for entry in rule_tags or ():
        if isinstance(entry, dict) and entry.get("rule") == rule:
            tags = [t for t in (entry.get("tags") or ()) if isinstance(t, str) and t]
            return tags or [ALWAYS]
    return [ALWAYS]


def select_rules(rules: list[str], rule_tags: list[dict], topics: set[str], small_talk: bool) -> list[str]:
    """Rules for this message, in their original order.
    Why: small talk needs only universal rules; unsure topics (empty set) send all rules so nothing
    relevant is missed; detected topics keep "always" rules plus matching topic rules.
    Example: select_rules(["Always warm", "Marriage rule", "Health rule"], tags, {"marriage"}, False)
    -> ["Always warm", "Marriage rule"]."""
    if not rules:
        return []
    if small_talk:
        return [rule for rule in rules if ALWAYS in tags_for(rule, rule_tags)]
    if not topics:
        return list(rules)
    return [
        rule for rule in rules
        if ALWAYS in (tags := tags_for(rule, rule_tags)) or (set(tags) & topics)
    ]
