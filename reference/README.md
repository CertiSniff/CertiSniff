# Brand watchlist

`brand_watchlist.csv` lists the 373 brands that detection looks for, in 7 buckets: work_accounts (70), payments (40), banking (87), shipping (43), social (31), crypto (37), shopping (65).

| Column | Meaning |
|---|---|
| `brand` | display name, e.g. `PayPal` |
| `bucket` | industry group, used for aggregates |
| `aliases` | strings to look for in domain names, `;`-separated, lowercase, no spaces (`paypal`; `amex;americanexpress`) |
| `official_domains` | the brand's real registered domains, `;`-separated |
| `context_required` | `TRUE` if the alias is a short or common word, so it only counts together with other evidence (see below) |
| `phishing_evidence_url` | a public report showing the brand is phished (filled in for 30 brands; not required) |

## How detection should use it

- **Allowlist:** a name is official, and never flagged, if its `registered_domain` is one of `official_domains`. That covers all subdomains too (`login.paypal.com` → `paypal.com`).
- **Same alias, other ending:** `<alias>.<other suffix>` (e.g. `amazon.com.ng`) may be a regional site the list doesn't have. Score it lower than a name that adds words or typos, rather than flagging it at full strength.
- **`context_required = TRUE`:** the alias alone doesn't flag a name. Also require one of:
  - the alias is a whole label or hyphen-separated token (`ing-secure.com`, not `booking.com`);
  - a second signal, such as a phishing keyword (`login`, `verify`, `secure`, `account`, `wallet`) or a lookalike character.

## Changes from the team's original list (Dec 5, 2026)

1. **`context_required` set to `TRUE` for 21 brands whose aliases are 4 characters or fewer:** GMX, Zoho, American Express, ANZ, ASB Bank, BDO Unibank, BMO, Citibank, DBS Bank, ING, MUFG Bank, NAB, Navy Federal Credit Union, PNC Bank, RBC Royal Bank, UBS, CTT Portugal, GLS, Bluesky, HTX, Aldi. As plain substrings they match ordinary words: `ing` in booking, `ubs` in subscription, `nab` in cannabis, `citi` in cities, `ctt` in scott, `aldi` in Italian surnames.
2. **The brands' own infrastructure added to `official_domains`.** These domains are among the largest in our Nov 14–30 data and contain a brand alias: `amazonaws.com` (Amazon), `cloudflarestorage.com` and `cloudflaressl.com` (Cloudflare), `googleapis.com` and `googleusercontent.com` (Google).
3. **Main regional and service domains added** for Amazon, Google, eBay, PayPal (`paypal.me`, `paypalobjects.com`), Facebook (`facebook.net`) and WhatsApp (`whatsapp.net`). 42 domains were added in total across fixes 2 and 3.

## Open decisions

These large registered domains in our data contain a brand alias but are **not** the brand's own. They are left off the allowlist on purpose. Decide whether to report them as findings or exclude them as bulk generators:

| Registered domain | Certificates (Nov 14–30) | Matches |
|---|---|---|
| `chatgpt.site` | 20.2M | ChatGPT |
| `workdaysuv.com`, `workdaysuvcareers.com`, `workdaysuvsite.com` | 13.7M together | Workday |
