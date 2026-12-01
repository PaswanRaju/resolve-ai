"""Pass 1: generate synthetic resolved IT tickets from the problem catalogue (archetypes.yaml).

Every ticket is built from one archetype (a kind of problem) and one of its root causes, so it
carries hidden labels saying what the right answer is. Step 8 uses those labels to measure
search quality automatically.

The output is deterministic: the same --seed and --end-date always give the same file.

    python -m seed.generate --n 2000 --seed 42 --out data/tickets.jsonl \\
        --queries 200 --queries-out ../evals/data/queries.jsonl
"""

import argparse
import json
import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml
from faker import Faker

CATALOGUE = Path(__file__).with_name("archetypes.yaml")
DEFAULT_END = date(2026, 11, 30)  # fixed, so the default output never changes
HISTORY_DAYS = 548  # about 18 months
AUTO_CLOSE_DAYS = 7  # like ServiceNow: resolved tickets close automatically after a week

# How messy the data is (see the build plan, step 3).
VAGUE_RATE = 0.10  # description too vague to diagnose ("laptop broken")
HINT_RATE = 0.6  # caller mentions a detail that points at the real cause
LAZY_RESOLUTION_RATE = 0.12  # resolution notes say "fixed"; the cause is only in the work notes
DUPLICATE_RATE = 0.03  # same incident reported by several people on the same day

PRIORITIES = {1: "1-critical", 2: "2-high", 3: "3-moderate", 4: "4-low"}
SITES = ["London", "Pune", "Bengaluru", "Austin", "Dublin", "Singapore", "Toronto", "Krakow"]
APPS = ["Workday", "Concur", "ServiceNow", "Power BI", "Tableau", "Coupa", "DocuSign", "Snowflake"]

TRIAGE_NOTES = [
    "Called the user on Teams and confirmed the issue.",
    "Contacted user, reproduced the problem over a screen share.",
    "Reached the user by phone. Issue confirmed, collecting details.",
    "Picked up ticket. Remote session with the user to look at the problem.",
]
VAGUE_TRIAGE_NOTES = [
    "Description is unclear. Called the user to get more details.",
    "Asked the user what exactly is not working. They sent a screenshot.",
]
CONFIRM_NOTES = [
    "User confirmed everything is working now.",
    "Checked back with the user the next day. No recurrence.",
    "User tested and confirmed. Leaving open a few hours to monitor.",
]
GREETINGS = ["Hi team, ", "Hello, ", "Hi IT, ", "Good morning, ", ""]
SIGN_OFFS = [" Thanks", " Thanks in advance.", " Please help asap.", " Regards", ""]


@dataclass(frozen=True)
class Choice:
    """One sampled problem: an archetype and one of its root causes."""

    archetype: dict[str, Any]
    cause: dict[str, Any]

    @property
    def root_cause_id(self) -> str:
        return f"{self.archetype['id']}/{self.cause['id']}"


def load_catalogue(path: Path = CATALOGUE) -> list[dict[str, Any]]:
    with path.open() as f:
        catalogue = yaml.safe_load(f)
    for a in catalogue:
        if not 2 <= len(a["causes"]) <= 4:
            raise ValueError(f"{a['id']}: expected 2 to 4 root causes")
        if len(a["describe"]) < 2:
            raise ValueError(f"{a['id']}: need 2+ descriptions (the last one is held out)")
    return catalogue


def split_templates(archetype: dict[str, Any], held_out: bool) -> tuple[list[str], list[str]]:
    """Return the (short, describe) templates for the corpus or for the held-out queries.

    The last description template of every archetype (and the last short description when
    there are 3 or more) is only used for test queries. So a test query never uses the same
    sentence as a past ticket, and search has to match on meaning, not copied text.
    """
    short, describe = archetype["short"], archetype["describe"]
    short_split = len(short) - 1 if len(short) >= 3 else len(short)
    if held_out:
        return short[short_split:] or short, describe[-1:]
    return short[:short_split], describe[:-1]


class Generator:
    def __init__(self, seed: int, end: date = DEFAULT_END, catalogue=None) -> None:
        self.rng = random.Random(seed)
        self.fake = Faker(["en_US", "en_GB", "en_IN"])
        self.fake.seed_instance(seed)
        self.catalogue = catalogue or load_catalogue()
        self.end = datetime.combine(end, time(18, 0), tzinfo=UTC)
        groups = sorted({a["group"] for a in self.catalogue})
        self.engineers = {
            g: [self._engineer() for _ in range(self.rng.randint(3, 5))] for g in groups
        }

    # ---- small helpers ----------------------------------------------------------------------

    def _engineer(self) -> str:
        return self.fake.name()

    def _caller(self) -> str:
        first, last = self.fake.first_name(), self.fake.last_name()
        return f"{first}.{last}".lower().replace(" ", "").replace("'", "")

    def _fill(self, text: str, slots: dict[str, str]) -> str:
        return text.format_map(slots)

    def _slots(self, archetype: dict[str, Any]) -> dict[str, str]:
        return {
            "ci": self.rng.choice(archetype["ci"]),
            "device": f"LT-{self.rng.randint(10000, 99999)}",
            "site": self.rng.choice(SITES),
            "n": str(self.rng.randint(2, 30)),
            "app": self.rng.choice(APPS),
        }

    def _pick(self) -> Choice:
        archetype = self.rng.choice(self.catalogue)
        return Choice(archetype, self.rng.choice(archetype["causes"]))

    def _created_at(self) -> datetime:
        """A random moment in the history window, mostly weekdays in office hours."""
        day = self.end - timedelta(days=self.rng.randint(0, HISTORY_DAYS))
        while day.weekday() >= 5 and self.rng.random() < 0.85:
            day -= timedelta(days=1)
        hour = self.rng.choice(range(8, 18)) if self.rng.random() < 0.9 else self.rng.randint(0, 23)
        return day.replace(hour=hour, minute=self.rng.randint(0, 59), second=0, microsecond=0)

    def _style(self, text: str) -> str:
        """Make caller text look typed by a real person: greetings, lower case, sign-offs."""
        r = self.rng.random()
        if r < 0.15:
            text = text.lower().rstrip(".")
        elif r < 0.45:
            text = self.rng.choice(GREETINGS) + text[0].lower() + text[1:]
        if self.rng.random() < 0.3:
            text += self.rng.choice(SIGN_OFFS)
        return text.strip()

    # ---- caller text ------------------------------------------------------------------------

    def caller_text(
        self, choice: Choice, slots: dict[str, str], *, held_out: bool, vague: bool
    ) -> tuple[str, str]:
        """Short description and description, as the caller would write them."""
        a = choice.archetype
        if vague:
            short = self.rng.choice(a["vague"])
            return short, self._style(short + self.rng.choice(["", ".", " pls help", "!!"]))
        shorts, describes = split_templates(a, held_out)
        short = self._fill(self.rng.choice(shorts), slots)
        description = self._fill(self.rng.choice(describes), slots)
        if choice.cause["hint"] and self.rng.random() < HINT_RATE:
            description += " " + self._fill(self.rng.choice(choice.cause["hint"]), slots)
        if self.rng.random() < 0.2:
            description += f" Laptop is {slots['device']}."
        return short[:160], self._style(description)

    # ---- engineer text ----------------------------------------------------------------------

    def _fix_text(self, steps: list[str], numbered: bool) -> str:
        if numbered:
            return "\n".join(f"{i}. {s}." for i, s in enumerate(steps, 1))
        return ". ".join(steps) + "."

    def work_history(
        self, choice: Choice, slots: dict[str, str], created: datetime, *, vague: bool, lazy: bool
    ) -> tuple[list[dict[str, Any]], str, str, datetime]:
        """Work notes, resolution notes, resolver and resolution time for one ticket."""
        a, c = choice.archetype, choice.cause
        engineer = self.rng.choice(self.engineers[a["group"]])
        fix_steps = [self._fill(s, slots) for s in c["fix"]]
        found = self._fill(self.rng.choice(c["found"]), slots)

        bodies = [self.rng.choice(VAGUE_TRIAGE_NOTES if vague else TRIAGE_NOTES)]
        checks = [self._fill(s, slots) for s in a["checks"]]
        bodies += self.rng.sample(checks, k=self.rng.randint(0, min(2, len(checks))))
        if lazy:
            # The only place the real cause is written down is the last work note.
            bodies.append(f"Found it. {found} Fixed: {self._fix_text(fix_steps, False)}")
        else:
            bodies.append(found)
            bodies.append("Applied fix:\n" + self._fix_text(fix_steps, True))
            if len(bodies) < 5 and self.rng.random() < 0.5:
                bodies.append(self.rng.choice(CONFIRM_NOTES))

        notes, at = [], created
        for body in bodies:
            at += timedelta(minutes=self.rng.randint(10, 60 * 30))
            notes.append({"author": engineer, "body": body, "created_at": at})
        resolved_at = at + timedelta(minutes=self.rng.randint(5, 120))

        summary = self._fill(c["summary"], slots)
        if lazy:
            resolution = self.rng.choice(
                ["Issue resolved, user confirmed.", "Fixed. See work notes.", "Resolved with user."]
            )
        elif self.rng.random() < 0.5:
            resolution = f"Root cause: {summary}. Fix: {self._fix_text(fix_steps, False)}"
        else:
            resolution = (
                f"Cause: {summary[0].lower() + summary[1:]}.\nResolution:\n"
                f"{self._fix_text(fix_steps, True)}\nConfirmed working with the user."
            )
        return notes, resolution, engineer, resolved_at

    # ---- tickets ----------------------------------------------------------------------------

    def ticket(
        self, choice: Choice, created: datetime | None = None, duplicate_group: str | None = None
    ) -> dict[str, Any]:
        a = choice.archetype
        slots = self._slots(a)
        vague = duplicate_group is None and self.rng.random() < VAGUE_RATE
        lazy = self.rng.random() < LAZY_RESOLUTION_RATE
        created = created or self._created_at()
        short, description = self.caller_text(choice, slots, held_out=False, vague=vague)
        notes, resolution, engineer, resolved_at = self.work_history(
            choice, slots, created, vague=vague, lazy=lazy
        )
        closed = resolved_at < self.end - timedelta(days=AUTO_CLOSE_DAYS)
        return {
            "short_description": short,
            "description": description,
            "category": a["category"],
            "subcategory": a["subcategory"],
            "configuration_item": slots["ci"],
            "priority": PRIORITIES[self.rng.choice(a["priority"])],
            "caller": self._caller(),
            "assignment_group": a["group"],
            "source": "synthetic",
            "status": "closed" if closed else "resolved",
            "work_notes": notes,
            "resolution_notes": resolution,
            "resolved_by": engineer,
            "resolved_at": resolved_at,
            "created_at": created,
            "updated_at": resolved_at,
            "labels": {
                "archetype_id": a["id"],
                "root_cause_id": choice.root_cause_id,
                "vague": vague,
                "duplicate_group": duplicate_group,
            },
        }

    def corpus(self, n: int) -> list[dict[str, Any]]:
        """n resolved tickets, oldest first."""
        tickets: list[dict[str, Any]] = []
        while len(tickets) < n:
            choice = self._pick()
            if self.rng.random() < DUPLICATE_RATE:
                # One incident hits several people at once: same cause, same morning.
                group = f"dup-{len(tickets):05d}"
                start = self._created_at()
                for _ in range(self.rng.randint(2, 4)):
                    start += timedelta(minutes=self.rng.randint(1, 90))
                    tickets.append(self.ticket(choice, start, duplicate_group=group))
            else:
                tickets.append(self.ticket(choice))
        tickets = tickets[:n]
        tickets.sort(key=lambda t: t["created_at"])
        return tickets

    def queries(self, n: int) -> list[dict[str, Any]]:
        """n new, unresolved tickets with their expected answer, for evaluation (step 8).

        They use held-out sentence templates and new callers, and they are never vague,
        because a test needs a ticket that can be answered in principle.
        """
        out = []
        for i in range(n):
            choice = self._pick()
            slots = self._slots(choice.archetype)
            short, description = self.caller_text(choice, slots, held_out=True, vague=False)
            out.append(
                {
                    "id": f"Q{i + 1:03d}",
                    "short_description": short,
                    "description": description,
                    "category": choice.archetype["category"],
                    "caller": self._caller(),
                    "expected": {
                        "archetype_id": choice.archetype["id"],
                        "root_cause_id": choice.root_cause_id,
                    },
                }
            )
        return out


def write_jsonl(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for row in rows:
            f.write(json.dumps(row, default=_json_default) + "\n")


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--n", type=int, default=2000, help="number of resolved tickets")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--end-date", type=date.fromisoformat, default=DEFAULT_END)
    parser.add_argument("--out", type=Path, default=Path("data/tickets.jsonl"))
    parser.add_argument("--queries", type=int, default=0, help="also write N held-out queries")
    parser.add_argument("--queries-out", type=Path, default=Path("../evals/data/queries.jsonl"))
    args = parser.parse_args(argv)

    tickets = Generator(args.seed, args.end_date).corpus(args.n)
    write_jsonl(tickets, args.out)
    print(f"Wrote {len(tickets)} tickets to {args.out}")
    if args.queries:
        # A different seed, so test callers and wording are independent of the corpus.
        queries = Generator(args.seed + 1, args.end_date).queries(args.queries)
        write_jsonl(queries, args.queries_out)
        print(f"Wrote {len(queries)} held-out queries to {args.queries_out}")


if __name__ == "__main__":
    main()
