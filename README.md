# Ads Reporting

Weekly Meta Ads reporting for a marketing team, running on Google Cloud.

Each week a pipeline pulls campaign performance and budgets from the Meta Marketing API, stores them in BigQuery, and asks Gemini to write a short **internal briefing** for the specialists and managers running each account. A small web UI lets the team manage client settings, read past reports and generate reports for any date range.

All numbers (pacing, deltas vs the previous period, frequency warnings) are calculated in Python. The model only writes the text, is told never to do its own arithmetic, and is told to say when a metric is missing.

## How it works

```
Meta Marketing API ──► ads-reporting-pilot (Cloud Run job, weekly)
                          │  pull campaign insights + budgets
                          ▼
                       BigQuery (dataset: ads_data)
                          │  compute metrics in Python
                          ▼
                       Gemini ──► internal briefing ──► report_history
                                                            ▲
                       ads-reporting-ui (Cloud Run service) ─┘
                          manage clients, read reports, run custom-range reports
```

Each briefing has three sections:

- **FLAGS**: budget over or under pace, frequency above 3.0, CTR below 1%, missing budget data, sharp changes vs last period, and anything in the account manager's notes.
- **PER CAMPAIGN**: spend, key metrics, budget pace and change vs the previous period.
- **RECOMMENDED FOCUS**: one or two priorities for the coming week.

## Repository layout

| Path | What it is |
| --- | --- |
| `ads-reporting-pilot/` | The pipeline, deployed as a Cloud Run **job** |
| `ads-reporting-pilot/main.py` | Entry point: loops over active clients, pulls data, writes the report |
| `ads-reporting-pilot/meta_pull.py` | Meta Marketing API calls (insights, campaign and ad set budgets) |
| `ads-reporting-pilot/bigquery_client.py` | Table setup and writes to BigQuery |
| `ads-reporting-pilot/ai_summary.py` | Metric calculation and the Gemini prompts (weekly and custom range) |
| `ads-reporting-pilot/config.py` | Settings and the `MODE` switch (`weekly`, `yesterday` or a fixed test range) |
| `ads-reporting-ui/` | Flask app, deployed as a Cloud Run **service** |
| `ads-reporting-ui/app.py` | Routes: client list and edit form, reports page, custom-range report |

### BigQuery tables (dataset `ads_data`)

| Table | Contents |
| --- | --- |
| `client_configs` | One row per client: name, goal, Meta ad account ID, account manager notes, active flag |
| `meta_campaigns` | Campaign insights per period |
| `campaign_budgets` | Append-only budget snapshots from Meta |
| `report_history` | Every generated report |

The pipeline creates the tables if they're missing, but the `ads_data` dataset must already exist.

## Setup

### Requirements

- A Google Cloud project with **billing enabled**, plus the Cloud Run, Cloud Build, Artifact Registry and BigQuery APIs
- A Meta access token with `ads_read` access to the ad accounts you report on
- A Gemini API key
- Python 3.12 and the `gcloud` CLI

### Configuration

Copy the example file and fill it in. `.env` is git-ignored, so never commit it.

```bash
cp ads-reporting-pilot/.env.example ads-reporting-pilot/.env
```

| Variable | Used by | Purpose |
| --- | --- | --- |
| `PROJECT_ID` | pipeline, UI | Google Cloud project ID |
| `META_AD_ACCOUNT_ID` | pipeline | Fallback ad account (each client normally sets its own in `client_configs`) |
| `META_ACCESS_TOKEN` | pipeline, UI | Meta Marketing API token |
| `GEMINI_API_KEY` | pipeline, UI | Gemini API key |

Create the dataset once:

```bash
bq mk --dataset "$PROJECT_ID:ads_data"
```

Then add your first client through the UI (or insert a row into `client_configs`). The pipeline only reports on clients marked `active`.

## Running locally

Both parts use Application Default Credentials for BigQuery. Log in once with:

```bash
gcloud auth application-default login
```

**Pipeline**, which reads `.env` itself:

```bash
cd ads-reporting-pilot
pip install -r requirements.txt
python3 main.py
```

**UI**, which reads its settings from environment variables:

```bash
cd ads-reporting-ui
pip install -r requirements.txt
set -a && . ../ads-reporting-pilot/.env && set +a
python3 app.py   # http://localhost:8080
```

## Deploying to Cloud Run

Pipeline job (keeps the job's existing environment variables on redeploy):

```bash
cd ads-reporting-pilot
gcloud run jobs deploy ads-reporting-job --source . --region us-central1 --project "$PROJECT_ID"
gcloud run jobs execute ads-reporting-job --region us-central1 --project "$PROJECT_ID" --wait
```

On the first deploy, also pass the four variables with `--set-env-vars`, or better, use `--set-secrets` with Secret Manager. To run it weekly, trigger the job from Cloud Scheduler (for example every Monday morning). In `weekly` mode it reports on the previous Monday–Sunday.

UI service:

```bash
cd ads-reporting-ui
gcloud run deploy ads-reporting-ui --source . --region us-central1 --project "$PROJECT_ID" \
  --no-allow-unauthenticated \
  --set-env-vars "PROJECT_ID=$PROJECT_ID,META_ACCESS_TOKEN=$META_ACCESS_TOKEN,GEMINI_API_KEY=$GEMINI_API_KEY"
```

## Security

- **Keep the UI private.** The app has no login of its own; access control comes from Cloud Run IAM. Always deploy with `--no-allow-unauthenticated` and grant `roles/run.invoker` only to your team.
- **Never commit `.env`.** It's ignored by `.gitignore`. Prefer Secret Manager over plain environment variables for production.
- If a token or key is ever exposed, rotate it in Meta Business Settings or Google AI Studio.
