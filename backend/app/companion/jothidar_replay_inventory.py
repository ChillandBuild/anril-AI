"""Validate a locally exported Jothidar chat inventory before replay."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from app.companion.keys import PROFILE_SEP, valid_profile_id, valid_user_id
from app.companion.release_b_engines.contract import Exchange, Owner

CUTOFF = datetime(2026, 12, 7, 18, 30, tzinfo=timezone.utc)
DUMMY_ACCOUNTS = frozenset({"28547", "865", "13988", "16332", "16331", "16330", "834", "15", "11"})
EXCLUDED_APP_ACCOUNT = "29689"
EXPECTED_ACCOUNTS = 214
EXPECTED_EARLIER = 106


def digest(*parts: object) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def exchange_id_for(owner: Owner, user_message_id: str) -> str:
    """The same saved message always gets the same exchange id."""
    return digest("jothidar-chat-replay-v1", owner.tenant_id, owner.agent_id, owner.user_id, owner.conversation_id,
                  user_message_id)


def require_timestamp(value: datetime) -> None:
    if value.utcoffset() is None:
        raise ValueError("Source timestamps must include their UTC offset")


@dataclass(frozen=True)
class ReplayScope:
    tenant_id: str
    agent_id: str

    def __post_init__(self) -> None:
        if not self.tenant_id.strip() or not self.agent_id.strip():
            raise ValueError("Explicit business and character IDs are required")


@dataclass(frozen=True)
class SourcePerson:
    tenant_id: str
    end_user_id: str
    external_person_key: str
    forgotten: bool = False
    chat_read_after: datetime | None = None

    def account_and_exclusion(self) -> tuple[str, str | None]:
        account, separator, profile = self.external_person_key.partition(PROFILE_SEP)
        if account.startswith("owner-test"):
            return account, "owner_test"
        if not valid_user_id(account) or (separator and not valid_profile_id(profile)):
            raise ValueError("Invalid external person identity")
        if account in DUMMY_ACCOUNTS:
            return account, "dummy_account"
        if account == EXCLUDED_APP_ACCOUNT:
            return account, "excluded_app_account"
        return account, None


@dataclass(frozen=True)
class SavedExchange:
    """An explicitly paired export of saved user and assistant rows from one conversation."""

    owner: Owner
    user_message_id: str
    assistant_message_id: str
    user_at: datetime
    assistant_at: datetime
    timezone_name: str
    user_text: str = field(repr=False)
    memory_allowed_when_said: bool
    erased: bool = False
    source_sequence: int | None = None

    def for_writer(self) -> Exchange:
        local_date = self.user_at.astimezone(ZoneInfo(self.timezone_name)).date().isoformat()
        return Exchange(
            exchange_id=exchange_id_for(self.owner, self.user_message_id),
            user_text=self.user_text,
            assistant_text="",
            observed_at=self.user_at,
            timezone_name=self.timezone_name,
            said_on=local_date,
        )


@dataclass(frozen=True)
class ReplayItem:
    owner: Owner
    exchange: Exchange = field(repr=False)
    user_message_id: str
    source_sequence: int = 0

    @property
    def source_id(self) -> str:
        return self.exchange.exchange_id

    @property
    def order(self) -> tuple[str, int]:
        return self.exchange.observed_at.astimezone(timezone.utc).isoformat(), self.source_sequence


@dataclass(frozen=True)
class Inventory:
    scope: ReplayScope
    through: datetime
    control_revision: str
    items: tuple[ReplayItem, ...] = field(repr=False)
    reason_counts: dict[str, int]
    eligible_accounts: int
    earlier_only_accounts: int
    eligible_profiles: int
    accounts: dict[str, str] = field(default_factory=dict, repr=False)      # person id → app account

    @property
    def baseline_matches(self) -> bool:
        return (self.eligible_accounts, self.earlier_only_accounts) == (EXPECTED_ACCOUNTS, EXPECTED_EARLIER)

    def report(self) -> dict:
        return {
            "eligible_exchanges": len(self.items),
            "eligible_accounts": self.eligible_accounts,
            "eligible_profiles": self.eligible_profiles,
            "earlier_only_accounts": self.earlier_only_accounts,
            "expected_accounts": EXPECTED_ACCOUNTS,
            "expected_earlier_only_accounts": EXPECTED_EARLIER,
            "baseline_matches": self.baseline_matches,
            "source_exchange_counts": dict(sorted(self.reason_counts.items())),
        }


def build_inventory(
    scope: ReplayScope,
    people: list[SourcePerson],
    exchanges: list[SavedExchange],
    *,
    through: datetime,
    control_revision: str,
) -> Inventory:
    """Build a full snapshot through one chat watermark and one privacy-control revision."""
    require_timestamp(through)
    if through < CUTOFF or not control_revision.strip():
        raise ValueError("Snapshot requires a valid watermark and privacy-control revision")
    identities = {}
    external_keys = set()
    for person in people:
        if (person.tenant_id != scope.tenant_id or not person.end_user_id.strip()
                or person.end_user_id in identities or person.external_person_key in external_keys):
            raise ValueError("Mismatched or duplicate person mapping")
        if person.chat_read_after is not None:
            require_timestamp(person.chat_read_after)
        identities[person.end_user_id] = (person, *person.account_and_exclusion())
        external_keys.add(person.external_person_key)

    items = []
    reasons = Counter()
    old_accounts = set()
    recent_accounts = set()
    eligible_accounts = set()
    profiles = set()
    messages = set()
    source_order = defaultdict(set)
    for row in exchanges:
        owner = row.owner
        if (owner.tenant_id, owner.agent_id) != (scope.tenant_id, scope.agent_id):
            raise ValueError("Exchange outside the named business and character")
        if owner.user_id not in identities or not owner.conversation_id:
            raise ValueError("Missing person or conversation mapping")
        require_timestamp(row.user_at)
        require_timestamp(row.assistant_at)
        if row.assistant_at < row.user_at:
            raise ValueError("Reply predates its linked user message")
        pair = {row.user_message_id, row.assistant_message_id}
        if len(pair) != 2 or any(not value.strip() for value in pair) or messages.intersection(pair):
            raise ValueError("Invalid or repeated source message ID in exchange")
        messages.update(pair)
        person, account, exclusion = identities[owner.user_id]
        if exclusion:
            reasons[exclusion] += 1
        elif person.forgotten or row.erased:
            reasons["forgotten_or_erased"] += 1
        elif row.assistant_at > through:
            reasons["after_watermark"] += 1
        elif person.chat_read_after is not None and row.user_at <= person.chat_read_after:
            reasons["deletion_boundary"] += 1
        elif row.user_at < CUTOFF:
            old_accounts.add(account)
            reasons["before_cutoff"] += 1
        else:
            recent_accounts.add(account)
            if row.memory_allowed_when_said is not True:
                reasons["memory_off_when_said"] += 1
                continue
            if not row.user_text.strip():
                reasons["empty_user_message"] += 1
                continue
            seq = 0 if row.source_sequence is None else row.source_sequence
            if type(seq) is not int or seq < 0:
                raise ValueError("Invalid source sequence")
            item = ReplayItem(owner, row.for_writer(), row.user_message_id, seq)
            if item.order in source_order[owner.user_id]:
                raise ValueError("Same-time exchanges require distinct source sequence values")
            source_order[owner.user_id].add(item.order)
            eligible_accounts.add(account)
            profiles.add(owner.user_id)
            reasons["eligible"] += 1
            items.append(item)
    items.sort(key=lambda item: (item.owner.user_id, item.order))
    return Inventory(scope, through, control_revision, tuple(items), dict(reasons),
                     len(eligible_accounts), len(old_accounts - recent_accounts), len(profiles),
                     {person: identities[person][1] for person in profiles})
