from google.cloud import bigquery
from config import PROJECT_ID, DATASET_ID
from datetime import datetime, timezone
import time 
import json
import io

client = bigquery.Client(project=PROJECT_ID)

def ensure_tables_exist():
    # meta_campaigns table
    schema = [
        bigquery.SchemaField("date_start", "DATE"),
        bigquery.SchemaField("date_stop", "DATE"),
        bigquery.SchemaField("period_type", "STRING"),
        bigquery.SchemaField("client_id", "STRING"),
        bigquery.SchemaField("client_name", "STRING"),
        bigquery.SchemaField("campaign_id", "STRING"),
        bigquery.SchemaField("campaign_name", "STRING"),
        bigquery.SchemaField("impressions", "INTEGER"),
        bigquery.SchemaField("link_clicks", "INTEGER"),
        bigquery.SchemaField("spend", "FLOAT"),
        bigquery.SchemaField("reach", "INTEGER"),
        bigquery.SchemaField("ctr", "FLOAT"),
        bigquery.SchemaField("cpc", "FLOAT"),
        bigquery.SchemaField("cpp", "FLOAT"),
        bigquery.SchemaField("frequency", "FLOAT"),
        bigquery.SchemaField("conversions", "INTEGER"),
        bigquery.SchemaField("platform", "STRING"),
        bigquery.SchemaField("inserted_at", "TIMESTAMP"),
    ]
    table_id = f"{PROJECT_ID}.{DATASET_ID}.meta_campaigns"
    try:
        client.get_table(table_id)
        print("Table meta_campaigns already exists.")
    except Exception:
        table = bigquery.Table(table_id, schema=schema)
        client.create_table(table)
        time.sleep(5)
        print("Created table meta_campaigns.")

    # campaign_budgets table — append-only snapshots, one batch per run
    budget_schema = [
        bigquery.SchemaField("client_id", "STRING"),
        bigquery.SchemaField("campaign_id", "STRING"),
        bigquery.SchemaField("campaign_name", "STRING"),
        bigquery.SchemaField("daily_budget", "FLOAT"),
        bigquery.SchemaField("lifetime_budget", "FLOAT"),
        bigquery.SchemaField("budget_source", "STRING"),
        bigquery.SchemaField("start_time", "STRING"),
        bigquery.SchemaField("stop_time", "STRING"),
        bigquery.SchemaField("fetched_at", "TIMESTAMP"),
    ]
    budget_table_id = f"{PROJECT_ID}.{DATASET_ID}.campaign_budgets"
    try:
        client.get_table(budget_table_id)
        print("Table campaign_budgets already exists.")
    except Exception:
        table = bigquery.Table(budget_table_id, schema=budget_schema)
        client.create_table(table)
        print("Created table campaign_budgets.")
        
    # client_configs table
    config_schema = [
        bigquery.SchemaField("client_id", "STRING"),
        bigquery.SchemaField("client_name", "STRING"),
        bigquery.SchemaField("industry", "STRING"),
        bigquery.SchemaField("primary_goal", "STRING"),
        bigquery.SchemaField("monthly_budget", "FLOAT"),
        bigquery.SchemaField("target_cpa", "FLOAT"),
        bigquery.SchemaField("target_roas", "FLOAT"),
        bigquery.SchemaField("key_campaigns", "STRING"),
        bigquery.SchemaField("custom_instructions", "STRING"),
        bigquery.SchemaField("report_tone", "STRING"),
        bigquery.SchemaField("meta_account_id", "STRING"),
        bigquery.SchemaField("active", "BOOL"),
    ]
    # report_history table
    history_schema = [
        bigquery.SchemaField("report_id", "STRING"),
        bigquery.SchemaField("client_id", "STRING"),
        bigquery.SchemaField("client_name", "STRING"),
        bigquery.SchemaField("period_start", "DATE"),
        bigquery.SchemaField("period_end", "DATE"),
        bigquery.SchemaField("period_type", "STRING"),
        bigquery.SchemaField("summary", "STRING"),
        bigquery.SchemaField("model_used", "STRING"),
        bigquery.SchemaField("generated_at", "TIMESTAMP"),
    ]
    history_table_id = f"{PROJECT_ID}.{DATASET_ID}.report_history"
    try:
        client.get_table(history_table_id)
        print("Table report_history already exists.")
    except Exception:
        table = bigquery.Table(history_table_id, schema=history_schema)
        client.create_table(table)
        print("Created table report_history.")
    config_table_id = f"{PROJECT_ID}.{DATASET_ID}.client_configs"
    try:
        client.get_table(config_table_id)
        print("Table client_configs already exists.")
    except Exception:
        table = bigquery.Table(config_table_id, schema=config_schema)
        client.create_table(table)
        print("Created table client_configs.")

def seed_test_client():
    table_id = f"{PROJECT_ID}.{DATASET_ID}.client_configs"
    query = f"SELECT COUNT(*) as count FROM `{table_id}` WHERE client_id = @client_id"
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("client_id", "STRING", "client_001"),
        ]
    )
    result = list(client.query(query, job_config=job_config).result())
    if result[0].count > 0:
        print("Test client already exists in client_configs.")
        return
    rows = [{
        "client_id": "client_001",
        "client_name": "Test Client",
        "industry": "Digital Marketing",
        "primary_goal": "Lead generation",
        "monthly_budget": 5000.0,
        "target_cpa": 50.0,
        "target_roas": 3.0,
        "key_campaigns": "all",
        "custom_instructions": "Flag if CPA exceeds target. Flag if spend is more than 10% ahead or behind monthly budget pacing. Always include a recommended action.",
        "report_tone": "formal",
        "meta_account_id": "client_001_meta",
        "active": True,
    }]
    client.insert_rows_json(table_id, rows)
    print("Test client seeded into client_configs.")

def get_active_clients():
    table_id = f"{PROJECT_ID}.{DATASET_ID}.client_configs"
    query = f"SELECT * FROM `{table_id}` WHERE active = true"
    results = list(client.query(query).result())
    print(f"Found {len(results)} active client(s).")
    return [dict(r) for r in results]

def save_campaign_budgets(budgets, client_id):
    if not budgets:
        print("No budgets to save.")
        return
    table_id = f"{PROJECT_ID}.{DATASET_ID}.campaign_budgets"
    now = datetime.now(timezone.utc).isoformat()

    records = []
    for b in budgets:
        records.append({
            "client_id": client_id,
            "campaign_id": b["campaign_id"],
            "campaign_name": b["campaign_name"],
            "daily_budget": b["daily_budget"],
            "lifetime_budget": b["lifetime_budget"],
            "budget_source": b["budget_source"],
            "start_time": b["start_time"],
            "stop_time": b["stop_time"],
            "fetched_at": now,
        })

    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
    )
    data_file = io.BytesIO("\n".join(json.dumps(r) for r in records).encode("utf-8"))
    load_job = client.load_table_from_file(data_file, table_id, job_config=job_config)
    load_job.result()
    print(f"Saved budget snapshot: {len(records)} campaign(s) for {client_id}.")


def save_meta_campaigns(rows, client_id="client_001", client_name="Test Client", period_type="custom"):
    table_id = f"{PROJECT_ID}.{DATASET_ID}.meta_campaigns"
    records = []
    for row in rows:
        conversions = 0
        for action in row.get("actions", []):
            if action.get("action_type") in ["offsite_conversion", "lead", "complete_registration"]:
                conversions += int(action.get("value", 0))
        records.append({
            "date_start": row.get("date_start"),
            "date_stop": row.get("date_stop"),
            "period_type": period_type,
            "client_id": client_id,
            "client_name": client_name,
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
            "platform": "meta",
            "inserted_at": datetime.now(timezone.utc).isoformat(),
        })

    # Delete existing rows covering the same period, so re-runs replace instead of duplicate
    periods = list(set((r["date_start"], r["date_stop"]) for r in records))
    for start, stop in periods:
        delete_query = f"DELETE FROM `{table_id}` WHERE date_start = @start AND date_stop = @stop"
        job_config_del = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("start", "DATE", start),
                bigquery.ScalarQueryParameter("stop", "DATE", stop),
            ]
        )
        client.query(delete_query, job_config=job_config_del).result()

    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
    )

    json_data = "\n".join([json.dumps(r) for r in records])
    data_file = io.BytesIO(json_data.encode("utf-8"))

    load_job = client.load_table_from_file(data_file, table_id, job_config=job_config)
    load_job.result()

    if load_job.errors:
        print(f"BigQuery load errors: {load_job.errors}")
    else:
        print(f"Saved {len(records)} rows to BigQuery.")

if __name__ == "__main__":
    ensure_tables_exist()
    seed_test_client()
