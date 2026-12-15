# Samruddhi AI

Samruddhi AI is a multi-agent portfolio analytics platform for Indian investors, running serverless on AWS. It turns a user's own holdings into readable reports, charts and retirement projections, through a team of AI agents whose every sentence is checked before anyone sees it.

It is an information and analytics service. It does not give investment advice, buy/sell/hold calls, price targets or model portfolios.

## What It Does

- **Any investment.** Search every NSE and BSE company, every AMFI mutual fund, and listings in the US, UK, Europe, Japan, Hong Kong, Singapore, Canada and Australia. Anything that isn't listed (a private company, a fixed deposit, gold, property) can be added by hand, valued by its owner and visible only to them.
- **Portfolio reports and charts.** Users sign in with Clerk, record accounts, holdings and transactions (by hand or from a broker's CSV, such as a Zerodha tradebook), and get AI-written analyses of their own portfolio: allocation, concentration, drift from their own targets, and questions worth taking to a SEBI-registered adviser.
- **Retirement projections.** Monte Carlo projections from the user's age, contributions and target income, shown as ranges.
- **Company pages and a watchlist.** Price, chart, sector, 52-week range and how much of it you hold. Facts only.
- **Delayed prices.** NSE and BSE prices at least 15 minutes delayed during the session, daily bars with candlestick charts, AMFI NAVs, and foreign closes shown in rupees at that day's exchange rate. Every price shows its as-of time, source and delay.
- **Performance.** Value history and XIRR from the user's own transactions.

## Architecture

- **Agents**: Planner (orchestrator), Tagger (instrument classification), Reporter (portfolio report), Charter (charts), Retirement (projections) and Compliance Checker (reviews every AI-written text), built with the OpenAI Agents SDK and coordinated over SQS.
- **Research agent** (optional): a Lambda container with Playwright MCP that gathers dated, sourced research twice each weekday for the knowledge base. Reports leave research out when it isn't deployed.
- **LLM**: Amazon Nova Pro on AWS Bedrock, through LiteLLM.
- **Knowledge base**: S3 Vectors with a SageMaker Serverless embedding endpoint (all-MiniLM-L6-v2); notes older than 14 days are not used.
- **Data**: Aurora Serverless v2 (PostgreSQL, Data API) for users, portfolios, transactions, the catalogue and jobs; DynamoDB for delayed intraday prices, so pages can poll without touching Aurora.
- **Schedules**: EventBridge Scheduler in IST for prices (every 5 minutes in session), end-of-day bars and NAVs, foreign closes and research runs.
- **Frontend**: NextJS (Pages Router, static export) on S3 and CloudFront, backed by a FastAPI Lambda API.
- **Trust and safety**: a guardrail that checks every figure against computed facts and blocks advice language, a Compliance Checker agent and a report judge that both fail closed, LangFuse traces and scores, eval suites with published pass rates, and an append-only audit log on S3 Object Lock from which any report can be replayed.

## Repository Layout

| Path | What's there |
|---|---|
| `backend/` | Agents, the API, the pricer, ingest and the shared `database` library (one uv project each) |
| `frontend/` | The NextJS app |
| `terraform/` | Independent Terraform directories, `2_sagemaker` to `11_audit`, each with its own state |
| `guides/` | Step-by-step deployment guides, parts 1-8 |
| `plans/` | The market intelligence plan and its backtest reference. Its market page, daily note and lump sum explorer are paused: `backend/market` and `backend/signals` are kept but not deployed |
| `scripts/` | Frontend deployment and local development |

## Deploying

1. Follow the guides in `guides/` in order, starting with `1_permissions.md`.
2. In each Terraform directory, copy `terraform.tfvars.example` to `terraform.tfvars` and fill it in. Every resource name starts with `name_prefix` (default `samruddhi`).
3. Package Lambdas with `uv run package_docker.py` in each backend directory (no Docker needed; uv downloads the Linux wheels).
4. Review every change with `terraform plan -out=<file>` before `terraform apply <file>`.

All Python runs through [uv](https://docs.astral.sh/uv/): `uv run <script>.py`, never `pip` or bare `python`.

## Data and Compliance

Yahoo Finance prices and search, and AMFI NAV files, are used for a private demo only. A public or paid launch needs licensed market data, and the regulatory positioning in `plans/realtime-market-intelligence.md` (section 10) should be confirmed with a securities lawyer.

## Tech Stack

Python (uv), OpenAI Agents SDK, LiteLLM, AWS Bedrock (Nova Pro), AWS Lambda, Aurora Serverless v2, DynamoDB, S3 Vectors, SageMaker, SQS, EventBridge Scheduler, API Gateway, CloudFront, S3 Object Lock, NextJS, Clerk, Terraform and LangFuse.

## License

MIT. See [LICENSE](LICENSE).
