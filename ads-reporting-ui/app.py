import os
from datetime import datetime, timezone
from flask import Flask, render_template, request, redirect, url_for
from google.cloud import bigquery
import uuid
import json
import io
import requests as http
from google import genai

META_ACCESS_TOKEN = os.environ.get("META_ACCESS_TOKEN", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
client_ai = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

app = Flask(__name__)

PROJECT_ID = os.environ["PROJECT_ID"]  # required; set on the Cloud Run service
DATASET_ID = "ads_data"
TABLE = f"{PROJECT_ID}.{DATASET_ID}.client_configs"

# Every editable field. (key, label, type)
FIELDS = [
    ("client_id", "Client ID (unique, no spaces)", "text"),
    ("client_name", "Client name", "text"),
    ("industry", "Industry", "text"),
    ("primary_goal", "Primary goal", "text"),
    ("monthly_budget", "Monthly budget", "number"),
    ("target_cpa", "Target CPA", "number"),
    ("target_roas", "Target ROAS", "number"),
    ("custom_instructions", "Custom AI instructions", "textarea"),
    ("meta_account_id", "Meta ad account ID", "text"),
    ("google_ads_account_id", "Google Ads account ID", "text"),
    ("active", "Active", "checkbox"),
]

def bq():
    return bigquery.Client(project=PROJECT_ID)

@app.route("/")
def list_clients():
    rows = list(bq().query(f"SELECT * FROM `{TABLE}` ORDER BY client_name").result())
    clients = [dict(r) for r in rows]
    return render_template("list.html", clients=clients)

@app.route("/client/new")
def new_client():
    blank = {k: "" for k, _, _ in FIELDS}
    blank["active"] = True
    return render_template("edit.html", client=blank, fields=FIELDS, is_new=True)

@app.route("/client/<client_id>")
def edit_client(client_id):
    query = f"SELECT * FROM `{TABLE}` WHERE client_id = @cid LIMIT 1"
    job_config = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("cid", "STRING", client_id),
    ])
    rows = list(bq().query(query, job_config=job_config).result())
    if not rows:
        return f"Client {client_id} not found", 404
    return render_template("edit.html", client=dict(rows[0]), fields=FIELDS, is_new=False)

@app.route("/client/<client_id>", methods=["POST"])
def save_client(client_id):
    if client_id == "__new__":
        client_id = request.form.get("client_id", "").strip()
    # Collect values from the form
    data = {}
    for key, _, ftype in FIELDS:
        if ftype == "checkbox":
            data[key] = key in request.form
        elif ftype == "number":
            val = request.form.get(key, "").strip()
            data[key] = float(val) if val else None
        else:
            data[key] = request.form.get(key, "").strip()

    now = datetime.now(timezone.utc).isoformat()

    # Does this client already exist?
    check = f"SELECT COUNT(*) AS c FROM `{TABLE}` WHERE client_id = @cid"
    jc = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("cid", "STRING", client_id),
    ])
    exists = list(bq().query(check, job_config=jc).result())[0].c > 0

    # Build parameters shared by both paths
    def param(key):
        _, _, ftype = next(f for f in FIELDS if f[0] == key)
        if ftype == "number":
            return bigquery.ScalarQueryParameter(key, "FLOAT64", data[key])
        if ftype == "checkbox":
            return bigquery.ScalarQueryParameter(key, "BOOL", data[key])
        return bigquery.ScalarQueryParameter(key, "STRING", data[key])

    if exists:
        set_clause = ", ".join(f"{k} = @{k}" for k, _, _ in FIELDS if k != "client_id")
        query = f"UPDATE `{TABLE}` SET {set_clause}, updated_at = @updated_at WHERE client_id = @client_id"
        params = [param(k) for k, _, _ in FIELDS]
        params.append(bigquery.ScalarQueryParameter("updated_at", "TIMESTAMP", now))
    else:
        cols = ", ".join(k for k, _, _ in FIELDS) + ", created_at, updated_at"
        placeholders = ", ".join(f"@{k}" for k, _, _ in FIELDS) + ", @created_at, @updated_at"
        query = f"INSERT INTO `{TABLE}` ({cols}) VALUES ({placeholders})"
        params = [param(k) for k, _, _ in FIELDS]
        params.append(bigquery.ScalarQueryParameter("created_at", "TIMESTAMP", now))
        params.append(bigquery.ScalarQueryParameter("updated_at", "TIMESTAMP", now))

    bq().query(query, job_config=bigquery.QueryJobConfig(query_parameters=params)).result()
    return redirect(url_for("list_clients"))

# ─── Reports ────────────────────────────────────────────────────

def fetch_meta_insights(account_id, since, until):
    url = f"https://graph.facebook.com/v19.0/act_{account_id}/insights"
    params = {
        "access_token": META_ACCESS_TOKEN,
        "level": "campaign",
        "time_range": json.dumps({"since": since, "until": until}),
        "fields": "campaign_id,campaign_name,impressions,inline_link_clicks,spend,reach,inline_link_click_ctr,cost_per_inline_link_click,cpp,frequency,actions,date_start,date_stop",
        "limit": 100,
    }
    data = http.get(url, params=params).json()
    if "error" in data:
        raise RuntimeError(data["error"]["message"])
    return data.get("data", [])


def fetch_lifetime_spend(campaign_id):
    url = f"https://graph.facebook.com/v19.0/{campaign_id}/insights"
    params = {"access_token": META_ACCESS_TOKEN, "fields": "spend", "date_preset": "maximum"}
    data = http.get(url, params=params).json().get("data", [])
    return float(data[0]["spend"]) if data else 0


def fetch_budgets(client_id):
    query = f"""
        SELECT * FROM `{PROJECT_ID}.{DATASET_ID}.campaign_budgets`
        WHERE client_id = @cid
        QUALIFY ROW_NUMBER() OVER (PARTITION BY campaign_id ORDER BY fetched_at DESC) = 1
    """
    jc = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("cid", "STRING", client_id)])
    return {r["campaign_id"]: dict(r) for r in bq().query(query, job_config=jc).result()}


def build_metrics_text(raw_rows, client_id):
    budgets = fetch_budgets(client_id)
    blocks = []
    for row in raw_rows:
        conversions = sum(
            int(a.get("value", 0)) for a in row.get("actions", [])
            if a.get("action_type") in ["offsite_conversion", "lead", "complete_registration"])
        cid = row.get("campaign_id", "")
        from datetime import date as _d
        start = _d.fromisoformat(row["date_start"]); stop = _d.fromisoformat(row["date_stop"])
        days = (stop - start).days + 1
        freq = float(row.get("frequency", 0))
        lines = [
            f"Campaign: {row.get('campaign_name','')}",
            f"- Period: {start} to {stop} ({days} days)",
            f"- Spend: ${float(row.get('spend',0)):.2f}",
            f"- Impressions: {int(row.get('impressions',0)):,} | Reach: {int(row.get('reach',0)):,} | Link clicks: {int(row.get('inline_link_clicks',0)):,}",
            f"- CTR: {float(row.get('inline_link_click_ctr',0)):.2f}% | CPC: ${float(row.get('cost_per_inline_link_click',0)):.2f}",
            f"- Frequency: {freq:.2f}" + (" (ABOVE 3.0 — audience fatigue)" if freq > 3.0 else ""),
            f"- Conversions: {conversions}",
        ]
        b = budgets.get(cid)
        if b and b.get("daily_budget"):
            pb = b["daily_budget"] * days
            pct = (float(row.get("spend",0)) / pb * 100) if pb else 0
            lines.append(f"- Current daily budget in Meta: ${b['daily_budget']:.2f}/day → ${pb:.2f} for this {days}-day period")
            lines.append(f"- Spend vs that budget: {pct:.0f}% ({'over' if pct>110 else 'under' if pct<90 else 'on'} pace)")
        elif b and b.get("lifetime_budget"):
            lt = fetch_lifetime_spend(cid)
            pct = (lt / b["lifetime_budget"] * 100) if b["lifetime_budget"] else 0
            lines.append(f"- Lifetime budget in Meta: ${b['lifetime_budget']:.2f}")
            lines.append(f"- Total spend to date: ${lt:.2f} ({pct:.0f}% of lifetime budget used)")
        else:
            lines.append("- No budget data available for this campaign in Meta.")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@app.route("/reports")
def reports_page():
    clients = list(bq().query(
        f"SELECT client_id, client_name FROM `{TABLE}` WHERE active = true ORDER BY client_name").result())
    history = list(bq().query(f"""
        SELECT client_name, period_start, period_end, period_type, summary, generated_at
        FROM `{PROJECT_ID}.{DATASET_ID}.report_history`
        ORDER BY generated_at DESC LIMIT 20""").result())
    return render_template("reports.html", clients=[dict(c) for c in clients],
                           history=[dict(h) for h in history], report=None, error=None)


@app.route("/reports/generate", methods=["POST"])
def generate_report():
    client_id = request.form.get("client_id", "")
    start = request.form.get("start_date", "")
    end = request.form.get("end_date", "")

    clients = list(bq().query(
        f"SELECT client_id, client_name FROM `{TABLE}` WHERE active = true ORDER BY client_name").result())
    clients = [dict(c) for c in clients]

    def page(report=None, error=None):
        history = list(bq().query(f"""
            SELECT client_name, period_start, period_end, period_type, summary, generated_at
            FROM `{PROJECT_ID}.{DATASET_ID}.report_history`
            ORDER BY generated_at DESC LIMIT 20""").result())
        return render_template("reports.html", clients=clients,
                               history=[dict(h) for h in history], report=report, error=error)

    if not (client_id and start and end):
        return page(error="Please select a client and both dates.")
    if end < start:
        return page(error="End date must be after start date.")

    jc = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("cid", "STRING", client_id)])
    rows = list(bq().query(f"SELECT * FROM `{TABLE}` WHERE client_id = @cid", job_config=jc).result())
    if not rows:
        return page(error="Client not found.")
    config = dict(rows[0])

    try:
        raw = fetch_meta_insights(config["meta_account_id"], start, end)
    except RuntimeError as e:
        return page(error=f"Meta API error: {e}")
    if not raw:
        return page(error="Meta returned no data for this range.")

    metrics_text = build_metrics_text(raw, client_id)

    prompt = f"""
You are producing an internal performance briefing for our digital marketing
team — the specialists and managers who manage this account. This is NOT a
client-facing report; write for people who already know the account and want
fast, specific, actionable signal. This covers a custom date range:
{start} to {end}.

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

Rules: Use the exact date range {start} to {end} — never invent a
month or period not present in the metrics. Short lines and bullet points are
encouraged — this is a working document, not client-facing copy. Be direct —
name the number and the problem, don't soften it. Never perform your own
arithmetic; if a metric isn't provided above, say it's missing rather than
guessing. Keep it under 350 words.
"""
    resp = client_ai.models.generate_content(model="gemini-3.6-flash", contents=prompt)
    summary = resp.text

    record = {
        "report_id": str(uuid.uuid4()), "client_id": client_id,
        "client_name": config["client_name"], "period_start": start,
        "period_end": end, "period_type": "custom", "summary": summary,
        "model_used": "gemini-3.6-flash",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    lj = bigquery.LoadJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
                                source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON)
    bq().load_table_from_file(io.BytesIO(json.dumps(record).encode()), 
                              f"{PROJECT_ID}.{DATASET_ID}.report_history", job_config=lj).result()

    return page(report={"client_name": config["client_name"], "start": start, "end": end, "summary": summary})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))