"""One-off script to tag an existing companion character's rules by topic.

    cd backend && python -m scripts.tag_companion_rules --tenant <id> --companion <id>
"""
import argparse
import asyncio

from app.companion import chip_repeats, rule_tagger, store


async def _run(tenant_id: str, companion_id: str) -> int:
    companion = await store.get_companion(tenant_id, companion_id)
    if not companion:
        print(f"Companion {companion_id} not found for tenant {tenant_id}")
        return 1
    rules = companion.get("rules") or []
    tagged = await rule_tagger.tag_rules(tenant_id, rules, list(chip_repeats.TOPIC_NAMES))
    await store.update_companion(tenant_id, companion_id, {"rule_tags": tagged})
    for entry in tagged:
        print(f"{entry['tags']}: {entry['rule']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tag a companion's rules by topic.")
    parser.add_argument("--tenant", required=True, help="Tenant ID")
    parser.add_argument("--companion", required=True, help="Companion ID")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args.tenant, args.companion))


if __name__ == "__main__":
    raise SystemExit(main())
