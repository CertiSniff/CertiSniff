"""Offline brand-lookalike screening for the Certificate Transparency domain table."""

from collections import defaultdict
import csv
from dataclasses import dataclass
import json
from pathlib import Path
import re

CONTEXT = frozenset({
    "account", "auth", "billing", "delivery", "login", "pay", "payment",
    "recover", "secure", "signin", "support", "track", "tracking", "verify", "wallet",
})
METHOD_ORDER = {"exact_alias": 0, "one_edit": 1, "transposition": 2}


def hostname(value):
    """Normalize a bare watchlist hostname while rejecting URLs and wildcards."""
    if not isinstance(value, str):
        raise ValueError("Official domains must be strings.")
    domain = value.strip().rstrip(".").encode("idna").decode("ascii").lower()
    if len(domain) > 253 or "." not in domain or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in domain.split(".")
    ) or not re.search(r"[a-z]", domain.rsplit(".", 1)[-1]):
        raise ValueError(f"Expected a bare official hostname, got {value!r}.")
    return domain


@dataclass(frozen=True)
class Brand:
    name: str
    bucket: str
    aliases: tuple[str, ...]
    official_domains: tuple[str, ...]
    context_required: bool = False


def _watchlist_rows(path):
    if path.suffix.lower() != ".csv":
        return json.loads(path.read_text(encoding="utf-8"))
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"brand", "bucket", "aliases", "official_domains"}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError("Watchlist CSV must include brand, bucket, aliases, and official_domains.")
        entries = []
        for row in reader:
            if None in row:
                raise ValueError(f"Watchlist CSV row {reader.line_num} has too many fields.")
            if not any(row.values()):
                continue
            context = (row.get("context_required") or "").strip().lower()
            if context not in {"", "false", "true"}:
                raise ValueError(f"Watchlist CSV row {reader.line_num}: use TRUE or FALSE for context_required.")
            entries.append({
                "brand": (row["brand"] or "").strip(),
                "bucket": (row["bucket"] or "").strip(),
                "aliases": [x.strip() for x in (row["aliases"] or "").lower().split(";") if x.strip()],
                "official_domains": [x.strip() for x in (row["official_domains"] or "").split(";") if x.strip()],
                "context_required": context == "true",
            })
        return entries


def load_watchlist(path):
    entries = _watchlist_rows(Path(path))
    if not isinstance(entries, list) or not entries:
        raise ValueError("The watchlist must contain at least one brand.")
    brands = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each watchlist entry must be a JSON object.")
        name, bucket = entry.get("brand"), entry.get("bucket")
        aliases, domains = entry.get("aliases"), entry.get("official_domains")
        require_context = entry.get("context_required", False)
        if (not isinstance(name, str) or not name.strip() or not isinstance(bucket, str)
                or not re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)*", bucket)):
            raise ValueError(f"Invalid brand or bucket in {entry!r}.")
        if not isinstance(aliases, list) or not aliases or not all(
            isinstance(alias, str) and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])", alias)
            for alias in aliases
        ):
            raise ValueError(f"{name}: aliases must be lowercase hostname labels of 3–63 characters.")
        if not isinstance(domains, list) or not domains or type(require_context) is not bool:
            raise ValueError(f"{name}: provide official domains and a boolean context_required.")
        name = name.strip()
        domains = [hostname(domain) for domain in domains]
        previous = brands.get(name.casefold())
        if previous:
            if previous.bucket != bucket or previous.context_required != require_context:
                raise ValueError(f"{name}: repeated entries must use the same bucket and context setting.")
            name = previous.name
            aliases = [*previous.aliases, *aliases]
            domains = [*previous.official_domains, *domains]
        brands[name.casefold()] = Brand(name, bucket, tuple(dict.fromkeys(aliases)),
                                         tuple(dict.fromkeys(domains)), require_context)
    return tuple(brands.values())


def deletions(value):
    return {value[:i] + value[i + 1:] for i in range(len(value))}


def match_method(alias, label):
    """Distinguish one Levenshtein edit from an adjacent swap."""
    if alias == label:
        return "exact_alias"
    difference = len(alias) - len(label)
    if abs(difference) == 1:
        shorter, longer = (label, alias) if difference > 0 else (alias, label)
        return "one_edit" if shorter in deletions(longer) else None
    if difference:
        return None
    positions = [i for i, (a, b) in enumerate(zip(alias, label)) if a != b]
    if len(positions) == 1:
        return "one_edit"
    if len(positions) == 2:
        i, j = positions
        if j == i + 1 and alias[i] == label[j] and alias[j] == label[i]:
            return "transposition"
    return None


def tokens(label):
    label = label.casefold()
    if label.startswith("xn--"):
        try:
            label = label.encode("ascii").decode("idna").casefold()
        except UnicodeError:
            return ()
    return tuple(dict.fromkeys(value for value in (label, *label.split("-")) if len(value) >= 3))


@dataclass(frozen=True)
class Hit:
    bucket: str
    brand: str
    alias: str
    matched_token: str
    match_method: str
    label_source: str
    context_signal: bool


class WatchlistMatcher:
    def __init__(self, watchlist):
        self.brands = defaultdict(list)
        self.by_deletion = defaultdict(set)
        self.official = set()
        for brand in watchlist:
            self.official.update(brand.official_domains)
            for alias in brand.aliases:
                self.brands[alias].append(brand)
                if len(alias) >= 5:
                    for short in deletions(alias):
                        self.by_deletion[short].add(alias)

    def candidate_aliases(self, label):
        matches = {label}
        if len(label) >= 4:
            matches.update(self.by_deletion.get(label, ()))
            for short in deletions(label):
                if len(short) >= 5 and short in self.brands:
                    matches.add(short)
                matches.update(self.by_deletion.get(short, ()))
        return {alias for alias in matches if alias in self.brands}

    def match(self, name, site_label, subdomain=None, platform=None):
        if not site_label:
            return ()
        # Walk label boundaries so an official hostname embedded in another name
        # never passes the allowlist. A shared hosting parent cannot vouch for tenants.
        name = name.lower().rstrip(".")
        labels = name.split(".")
        for i in range(len(labels) - 1):
            suffix = ".".join(labels[i:])
            if suffix in self.official and (i == 0 or suffix != platform):
                return ()
        sources = [(site_label, "site")]
        if subdomain:
            sources.extend((label, "subdomain") for label in subdomain.split("."))
        labels_to_check = [(token, origin) for label, origin in sources for token in tokens(label)]
        context = any(token in CONTEXT for token, _ in labels_to_check)
        best = {}
        for token, origin in labels_to_check:
            for alias in self.candidate_aliases(token):
                method = match_method(alias, token)
                if not method or (len(alias) < 5 and method != "exact_alias"):
                    continue
                for brand in self.brands[alias]:
                    if (len(alias) < 5 or brand.context_required) and not context:
                        continue
                    hit = Hit(brand.bucket, brand.name, alias, token, method, origin, context)
                    order = (METHOD_ORDER[method], origin != "site", alias, token)
                    if brand.name not in best or order < best[brand.name][0]:
                        best[brand.name] = (order, hit)
        return tuple(best[name][1] for name in sorted(best))
