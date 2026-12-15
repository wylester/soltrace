# SolTrace

**Evidence-first Solana Research Agent**

*Evidence before inference.*

SolTrace turns Solana on-chain transactions and CoinGecko market data into structured AI research briefs backed by explicit evidence. Built for the Long Tail AI Agents Hackathon.

## Problem

Raw transactions are hard to interpret. An AI summary can mistake a transfer for a trade or assign an intent that the data cannot support. SolTrace gathers evidence, performs verifiable calculations in code, and gives the model a restricted set of supported statements.

## Features

- Manually scan up to 20 recent finalized transactions for a wallet and identify native SOL transfers.
- View CoinGecko market data, query-time USD estimates, and status against a user-supplied threshold.
- Generate an optional evidence-constrained report with facts, inferences, and unknowns for one qualifying transfer per scan.
- Inspect machine-readable evidence, data timestamps, partial scan coverage, and safe error messages in the browser.

## Architecture

```text
Wallet + threshold -> Monitor service -> Solana RPC -> Transfer parser
                             |
                             +-> CoinGecko snapshot -> Valuation + threshold
                                                           |
                                          Evidence -> OpenRouter (optional)
                                                           |
                                          Local validation -> Web / CLI JSON
```

Code derives the transfer amount, calculates the USD estimate, and applies the threshold before the model sees the evidence. SolTrace has no trade execution path.

## How CoinGecko API is used

The backend calls `GET https://pro-api.coingecko.com/api/v3/simple/price` for Solana in USD. It requests the current SOL/USD price, market cap, 24-hour volume, 24-hour price change, and the provider's last price update time. A batch of transfers shares one price snapshot.

SolTrace records the provider update and retrieval times separately. By default the price must be valid and no more than 300 seconds old at valuation. Python `Decimal` preserves decimal precision while computing `lamports / 1,000,000,000 × price_usd` and comparing it with the threshold before display rounding. The valuation reflects the price when the scan queried CoinGecko. The USD value when the transfer occurred remains unknown. When the price is missing, invalid, stale, or unavailable, SOL transfer evidence is retained and the USD threshold state is `unknown` for non-self transfers. Self-transfers are excluded from reporting.

[Data provided by CoinGecko API](https://www.coingecko.com/en/api)

## How Solana is used

SolTrace uses mainnet Solana JSON-RPC. `getSignaturesForAddress` lists recent finalized signatures. `getTransaction` retrieves finalized details with `jsonParsed` encoding and supports transaction versions through V1. The parser identifies successful, top-level `transfer` instructions from the System Program that involve the monitored wallet. The instruction's `lamports` field supplies the transfer amount. The transaction fee, fee payer, and wallet balance change are separate fields.

The transaction signature and zero-based instruction index identify the transfer for inspection. SPL Token and WSOL transfers, internal instructions, DEX and staking analysis, and on-chain report attestation are outside the current scope.

## Evidence Model

| ID | Evidence |
| --- | --- |
| E1 | Solana RPC transaction and transfer instruction |
| E2 | CoinGecko price snapshot, timestamps, and market metrics |
| E3 | Local USD valuation and threshold comparison |
| E4 | Evidence limits and unresolved information |

The model organizes approved statements into **Facts**, **Inferences**, and **Unknowns**. Local validation checks the three sections, evidence references, and required factual claims against the input evidence. The model operates within the supplied evidence and approved statements. It has no autonomous tools.

## Technology Stack

Python 3.14.5, Python standard-library HTTP server and `unittest`, vanilla HTML/CSS/JavaScript, Solana JSON-RPC, CoinGecko Pro API, OpenRouter with NVIDIA Nemotron, and Git.

## Getting Started

Use Python 3.14.5. Live scanning needs network access to Solana RPC and a CoinGecko Pro key for USD valuations. AI reports optionally use an OpenRouter key and network access to OpenRouter.

Clone the repository when its public URL is available, or start from an existing checkout. Replace `<repository-url>` with the actual Git remote.

```powershell
git clone <repository-url>
```

From the project root on Windows PowerShell:

```powershell
Copy-Item .env.example .env
python -B web_server.py --port 8765
```

Before a live run, set `COINGECKO_API_KEY` in your local `.env`. Set `OPENROUTER_API_KEY` only if you want AI reports. Keep `.env` local. Open [the dashboard](http://127.0.0.1:8765/).

```powershell
python -B main.py --wallet EMeWnq5NMc5c5TZVqmdghSBGc7x8rMMzMss5rP8i1hgj --threshold-usd 0.01 --limit 10
python -m unittest discover -s tests -v
```

AI is off by default. Add `--ai-report` to the CLI command or enable the browser switch for one optional report per scan. On terminals with a legacy code page, use `python -X utf8 -B` if Chinese terminal output cannot be displayed.

## Verified Demonstration

| Dec 15, 2026 verified scan | Saved result |
| --- | --- |
| Finalized transactions obtained and parsed | 10 / 10 |
| Qualifying native SOL transfers | 1 outgoing |
| Transfer amount | 0.001488440 SOL |
| CoinGecko price at scan | $55.69 / SOL |
| Query-time estimate | $0.08289122360 |
| Demonstration threshold | $0.01, deliberately low to show filtering |
| AI report | Generated via OpenRouter and validated locally |

The transfer occurred on November 20, 2026 (UTC). The December 15 scan used its own market snapshot. It did not recover the price on the transaction date.

## Public Demo

The static demo in `docs/` replays the archived verification above. It needs no API keys or live API calls. The Python application provides live scanning locally.

To try the replay locally, run `python -B -m http.server 8768 --bind 127.0.0.1 --directory docs`, then open [the local replay](http://127.0.0.1:8768/). The GitHub Pages link will be added after publication.

## Screenshots

**Local scanner**

![SolTrace local scanner with wallet, threshold and scan settings](docs/screenshots/01-monitor-interface.png)

**Verified replay**

![Archived native SOL transfer and CoinGecko snapshot](docs/screenshots/02-transaction-analysis.png)

![Archived AI report with facts, inferences, and unknowns](docs/screenshots/03-ai-report.png)

![Archived structured evidence JSON](docs/screenshots/04-evidence-json.png)

## Testing

104 offline Python tests cover parsing, RPC and market-data errors, Decimal valuation, evidence, AI response validation, orchestration, HTTP handling, and CLI JSON output. The December 15 browser run used real Solana RPC, CoinGecko Pro, and OpenRouter and produced a locally validated report. The static replay separately exercises the browser display with the saved result.

## Design Decisions

- Deterministic parsing and valuation run before any optional AI request.
- Evidence IDs link report statements back to sources and limits. Local validation checks the permitted statements.
- API credentials stay in the backend. A scan can keep its transfer evidence when the market lookup or report fails.
- A scan requests at most one AI report and reports partial coverage explicitly.

## Current Limitations

Manual scans cover a bounded number of recent transactions and only top-level native SOL transfers. SPL Token, DEX, staking, inner instructions, and report attestation are outside scope. USD estimates use query-time prices. Research briefs depend on evidence quality and external API availability or rate limits. The public demo is a static replay. The available evidence cannot establish wallet ownership, transfer intent, or whether a sale occurred. The application provides neither trade execution nor price predictions.

## Future Work

Proposed work includes historical pricing, broader transaction coverage, persistent monitoring, expanded evidence-backed analysis, and Solana Devnet report-hash attestation.

## Development and Acknowledgements

SolTrace is an AI-assisted learning and engineering project. The project owner defined the requirements and business rules, reviewed milestones, and directed verification. Codex assisted with technical design, implementation, tests, and delivery.

- [CoinGecko Simple Price documentation](https://docs.coingecko.com/reference/simple-price) for market data.
- [Solana RPC documentation](https://solana.com/docs/rpc) for transaction data and [OpenRouter documentation](https://openrouter.ai/docs) for model access. NVIDIA Nemotron produced the archived report.
- [Superteam Long Tail Hackathon](https://superteam.fun/earn/hackathon/long-tail/) and the [Builder Kit](https://faint-thicket-5vqq.here.now/) for track and submission guidance.
- [Playwright](https://playwright.dev/), [Pillow](https://python-pillow.org/), and [FFmpeg](https://ffmpeg.org/) for demo capture and production.

## Disclaimer

SolTrace is an experimental research tool. Its reports are limited by the available evidence and do not constitute investment advice.
