from meta_pull import pull_meta_campaigns, pull_campaign_budgets
from bigquery_client import ensure_tables_exist, save_meta_campaigns, save_campaign_budgets, get_active_clients
from ai_summary import generate_summary


print("=== Ads Reporting Pilot ===")

ensure_tables_exist()

clients = get_active_clients()
if not clients:
    print("No active clients found. Exiting.")
    exit()

results = {"ok": [], "failed": []}

for c in clients:
    name = c["client_name"]
    print(f"\n──── Processing {name} ({c['client_id']}) ────")
    try:
        rows, period_type = pull_meta_campaigns(ad_account_id=c["meta_account_id"])
        if not rows:
            print(f"No data for {name} — skipping.")
            results["failed"].append((name, "no data returned"))
            continue

        save_meta_campaigns(
            rows,
            client_id=c["client_id"],
            client_name=name,
            period_type=period_type,
        )
        budgets = pull_campaign_budgets(ad_account_id=c["meta_account_id"])
        save_campaign_budgets(budgets, client_id=c["client_id"])
        generate_summary(client_id=c["client_id"])
        results["ok"].append(name)

    except Exception as e:
        print(f"ERROR processing {name}: {e}")
        results["failed"].append((name, str(e)))
        continue

print("\n=== Run complete ===")
print(f"Succeeded: {results['ok'] or 'none'}")
if results["failed"]:
    print(f"Failed: {results['failed']}")