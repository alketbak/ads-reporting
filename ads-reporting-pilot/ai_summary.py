import os
import uuid
import json
import io
from datetime import datetime, timezone
from dotenv import load_dotenv
from google import genai
from google.cloud import bigquery
from config import PROJECT_ID, DATASET_ID

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
client_ai = genai.Client(api_key=GEMINI_API_KEY)


def get_client_config(client_id):
    bq_client = bigquery.Client(project=PROJECT_ID)
    query = f"""
        SELECT * FROM `{PROJECT_ID}.{DATASET_ID}.client_configs`
        WHERE client_id = @client_id
        LIMIT 1
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("client_id", "STRING", client_id),
        ]
    )
    results = list(bq_client.query(query, job_config=job_config).result())
    if not results:
        print(f"No client config found for {client_id}")
        return None
    return dict(results[0])


def get_campaign_data(client_id):
    bq_client = bigquery.Client(project=PROJECT_ID)
    query = f"""
        SELECT * FROM `{PROJECT_ID}.{DATASET_ID}.meta_campaigns`
        WHERE client_id = @client_id
        AND period_type = 'weekly'
        AND date_start IN (
            SELECT DISTINCT date_start FROM `{PROJECT_ID}.{DATASET_ID}.meta_campaigns`
            WHERE client_id = @client_id AND period_type = 'weekly'
            ORDER BY date_start DESC
            LIMIT 2
        )
        ORDER BY campaign_id, date_start DESC
    """
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("client_id", "STRING", client_id),
    ])
    results = list(bq_client.query(query, job_config=job_config).result())
    return [dict(r) for r in results]


def get_campaign_budgets(client_id):
    """Latest budget snapshot per campaign (table is append-only history)."""
    bq_client = bigquery.Client(project=PROJECT_ID)
    query = f"""
        SELECT * FROM `{PROJECT_ID}.{DATASET_ID}.campaign_budgets`
        WHERE client_id = @client_id
        QUALIFY ROW_NUMBER() OVER (PARTITION BY campaign_id ORDER BY fetched_at DESC) = 1
    """
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("client_id", "STRING", client_id),
    ])
    results = list(bq_client.query(query, job_config=job_config).result())
    return {r["campaign_id"]: dict(r) for r in results}


def get_lifetime_spend(campaign_id):
    """True all-time spend for a campaign, straight from Meta."""
    import requests
    from config import META_ACCESS_TOKEN
    url = f"https://graph.facebook.com/v19.0/{campaign_id}/insights"
    params = {
        "access_token": META_ACCESS_TOKEN,
        "fields": "spend",
        "date_preset": "maximum",
    }
    resp = requests.get(url, params=params).json()
    data = resp.get("data", [])
    if not data:
        return 0
    return float(data[0].get("spend", 0))


def compute_metrics(campaigns, config, client_id):
    """Per-campaign metrics with real Meta budgets. All arithmetic in Python."""
    budgets = get_campaign_budgets(client_id)

    by_campaign = {}
    for c in campaigns:
        by_campaign.setdefault(c["campaign_id"], []).append(c)
    for cid in by_campaign:
        by_campaign[cid].sort(key=lambda r: r["date_start"], reverse=True)

    campaign_blocks = []

    for cid, rows in by_campaign.items():
        current = rows[0]
        previous = rows[1] if len(rows) > 1 else None
        start, stop = current["date_start"], current["date_stop"]
        days = (stop - start).days + 1

        lines = [
            f"Campaign: {current['campaign_name']}",
            f"- Period: {start} to {stop} ({days} days)",
            f"- Spend: ${current['spend']:.2f}",
            f"- Impressions: {current['impressions']:,} | Reach: {current['reach']:,} | Link clicks: {current['link_clicks']:,}",
            f"- CTR: {current['ctr']:.2f}% | CPC: ${current['cpc']:.2f}",
            f"- Frequency: {current['frequency']:.2f}" + (" (ABOVE 3.0 — audience fatigue)" if current['frequency'] > 3.0 else ""),
            f"- Conversions: {current['conversions']}",
        ]

        b = budgets.get(cid)
        if b and b["daily_budget"]:
            period_budget = b["daily_budget"] * days
            pace_pct = (current["spend"] / period_budget * 100) if period_budget else 0
            src = "campaign-level (CBO)" if b["budget_source"] == "campaign" else "sum of active ad sets"
            lines.append(f"- Current daily budget in Meta: ${b['daily_budget']:.2f}/day ({src}) → ${period_budget:.2f} for a {days}-day period")
            lines.append(f"- Spend vs that budget: {pace_pct:.0f}% ({'over' if pace_pct > 110 else 'under' if pace_pct < 90 else 'on'} pace)")
            lines.append("- Note: budget shown is the CURRENT Meta setting; it may have changed during the reporting period.")
        elif b and b["lifetime_budget"]:
            lifetime_spend = get_lifetime_spend(cid)
            pct_used = (lifetime_spend / b["lifetime_budget"] * 100) if b["lifetime_budget"] else 0
            lines.append(f"- Lifetime budget in Meta: ${b['lifetime_budget']:.2f}")
            lines.append(f"- Total spend recorded to date: ${lifetime_spend:.2f} ({pct_used:.0f}% of lifetime budget used)")
        else:
            lines.append("- No budget data available for this campaign in Meta.")

        if previous:
            def delta(cur, prev):
                return f"{((cur - prev) / prev * 100):+.0f}%" if prev else "n/a"
            lines.append(f"- Previous period ({previous['date_start']} to {previous['date_stop']}): spend ${previous['spend']:.2f}, clicks {previous['link_clicks']:,}, frequency {previous['frequency']:.2f}")
            lines.append(f"- Change vs previous: spend {delta(current['spend'], previous['spend'])}, clicks {delta(current['link_clicks'], previous['link_clicks'])}, frequency {delta(current['frequency'], previous['frequency'])}")
        else:
            lines.append("- No previous period data available for comparison.")

        campaign_blocks.append("\n".join(lines))

    return "\n\n".join(campaign_blocks)


def save_report(client_id, client_name, period_start, period_end, period_type, summary, model_used):
    bq_client = bigquery.Client(project=PROJECT_ID)
    table_id = f"{PROJECT_ID}.{DATASET_ID}.report_history"

    record = {
        "report_id": str(uuid.uuid4()),
        "client_id": client_id,
        "client_name": client_name,
        "period_start": str(period_start),
        "period_end": str(period_end),
        "period_type": period_type,
        "summary": summary,
        "model_used": model_used,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
    )
    data_file = io.BytesIO(json.dumps(record).encode("utf-8"))
    load_job = bq_client.load_table_from_file(data_file, table_id, job_config=job_config)
    load_job.result()
    print(f"Report saved to report_history ({record['report_id'][:8]}).")


def generate_summary(client_id="client_001"):
    print(f"Reading client config for {client_id}...")
    config = get_client_config(client_id)
    if not config:
        return None

    print(f"Reading campaign data for {client_id}...")
    campaigns = get_campaign_data(client_id)
    if not campaigns:
        print("No campaign data found.")
        return None

    metrics_text = compute_metrics(campaigns, config, client_id)

    prompt = f"""
You are producing an internal weekly performance briefing for our digital
marketing team — the specialists and managers who manage this account. This is
NOT a client-facing report; write for people who already know the account and
want fast, specific, actionable signal.

ACCOUNT CONTEXT:
- Client: {config['client_name']}
- Industry: {config['industry']}
- Primary goal: {config['primary_goal']}
- Notes from the account manager: {config['custom_instructions']}

PRE-CALCULATED METRICS (authoritative — organized per campaign; use these numbers, do NOT recalculate anything):
{metrics_text}

Write the internal briefing with this structure:

FLAGS — list anything that needs attention: budget over/under pace, frequency
above 3.0, CTR below 1%, a campaign with no budget data, a sharp change vs the
previous period, or anything called out in the account manager's notes above.
If nothing needs attention, say so explicitly ("No flags this week."). One line
per flag, specific numbers included.

PER CAMPAIGN — for each campaign: spend, key metrics, budget pace, change vs
the previous period where provided, and one line on what's working or not. Be
terse — this is for someone who already knows the account.

RECOMMENDED FOCUS — one or two concrete priorities for the coming week, tied to
the flags above.

Rules: Use only the periods present in the metrics — never invent a date range.
Short lines and bullet points are encouraged — this is a working document, not
client-facing copy. Be direct — name the number and the problem, don't soften
it. Never perform your own arithmetic; if a metric isn't provided above, say
it's missing rather than guessing. Keep it under 350 words.
"""

    print("Sending to Gemini...")
    response = client_ai.models.generate_content(
        model="gemini-3.6-flash",
        contents=prompt
    )
    summary = response.text
    print("\n=== AI SUMMARY ===")
    print(summary)
    print("==================\n")

    period_start = min(c["date_start"] for c in campaigns)
    period_end = max(c["date_stop"] for c in campaigns)
    save_report(
        client_id=client_id,
        client_name=config["client_name"],
        period_start=period_start,
        period_end=period_end,
        period_type=campaigns[0]["period_type"],
        summary=summary,
        model_used="gemini-3.6-flash",
    )
    return summary

def generate_custom_report(client_id, start_date, end_date):
    """Custom date-range report: pulls fresh from Meta, computes in memory,
    saves ONLY the finished report to report_history. Never writes to
    meta_campaigns — weekly history stays clean."""
    from meta_pull import pull_meta_campaigns, pull_campaign_budgets
    from datetime import date as _date

    print(f"Custom report for {client_id}: {start_date} to {end_date}")
    config = get_client_config(client_id)
    if not config:
        return None

    raw_rows, _ = pull_meta_campaigns(
        ad_account_id=config["meta_account_id"],
        since=start_date,
        until=end_date,
    )
    if not raw_rows:
        print("No data returned from Meta for this range.")
        return None

    # Shape the raw Meta rows like meta_campaigns rows, in memory only
    campaigns = []
    for row in raw_rows:
        conversions = 0
        for action in row.get("actions", []):
            if action.get("action_type") in ["offsite_conversion", "lead", "complete_registration"]:
                conversions += int(action.get("value", 0))
        campaigns.append({
            "date_start": _date.fromisoformat(row["date_start"]),
            "date_stop": _date.fromisoformat(row["date_stop"]),
            "period_type": "custom",
            "campaign_id": row.get("campaign_id", ""),
            "campaign_name": row.get("campaign_name", ""),
            "impressions": int(row.get("impressions", 0)),
            "link_clicks": int(row.get("inline_link_clicks", 0)),
            "spend": float(row.get("spend", 0)),
            "reach": int(row.get("reach", 0)),
            "ctr": float(row.get("inline_link_click_ctr", 0)),
            "cpc": float(row.get("cost_per_inline_link_click", 0)),
            "cpp": float(row.get("cpp", 0)),
            "frequency": float(row.get("frequency", 0)),
            "conversions": conversions,
        })

    metrics_text = compute_metrics(campaigns, config, client_id)

    prompt = f"""
You are producing an internal performance briefing for our digital marketing
team — the specialists and managers who manage this account. This is NOT a
client-facing report; write for people who already know the account and want
fast, specific, actionable signal. This covers a custom date range:
{start_date} to {end_date}.

ACCOUNT CONTEXT:
- Client: {config['client_name']}
- Industry: {config['industry']}
- Primary goal: {config['primary_goal']}
- Notes from the account manager: {config['custom_instructions']}

PRE-CALCULATED METRICS (authoritative — organized per campaign; use these numbers, do NOT recalculate anything):
{metrics_text}

Write the internal briefing with this structure:

FLAGS — list anything that needs attention: budget over/under pace, frequency
above 3.0, CTR below 1%, a campaign with no budget data, or anything called
out in the account manager's notes above. If nothing needs attention, say so
explicitly ("No flags this period."). One line per flag, specific numbers
included.

PER CAMPAIGN — for each campaign: spend, key metrics, budget pace, one line
on what's working or not. Be terse — this is for someone who already knows
the account.

RECOMMENDED ACTION — one or two concrete next steps, tied to the flags above.

Rules: Use the exact date range {start_date} to {end_date} — never invent a
month or period not present in the metrics. Short lines and bullet points are
encouraged — this is a working document, not client-facing copy. Be direct —
name the number and the problem, don't soften it. Never perform your own
arithmetic; if a metric isn't provided above, say it's missing rather than
guessing. Keep it under 350 words.
"""

    print("Sending to Gemini...")
    response = client_ai.models.generate_content(
        model="gemini-3.6-flash",
        contents=prompt
    )
    summary = response.text
    print("\n=== CUSTOM REPORT ===")
    print(summary)
    print("=====================\n")

    save_report(
        client_id=client_id,
        client_name=config["client_name"],
        period_start=start_date,
        period_end=end_date,
        period_type="custom",
        summary=summary,
        model_used="gemini-3.6-flash",
    )
    return summary


if __name__ == "__main__":
    generate_summary()