import requests
from config import META_ACCESS_TOKEN, META_AD_ACCOUNT_ID, get_time_range


def pull_meta_campaigns(ad_account_id=None, since=None, until=None):
    """Pull campaign insights. Date range comes from MODE unless an explicit
    since/until pair is given (used by custom-range reports)."""
    if since and until:
        time_range = {"since": since, "until": until}
        period_type = "custom"
    else:
        time_range, period_type = get_time_range()
    account = ad_account_id or META_AD_ACCOUNT_ID
    url = f"https://graph.facebook.com/v19.0/act_{account}/insights"

    params = {
        "access_token": META_ACCESS_TOKEN,
        "level": "campaign",
        "time_range": f'{{"since":"{time_range["since"]}","until":"{time_range["until"]}"}}',
        "fields": "campaign_id,campaign_name,impressions,inline_link_clicks,spend,reach,inline_link_click_ctr,cost_per_inline_link_click,cpp,frequency,actions,date_start,date_stop",
        "limit": 100
    }

    print(f"Pulling Meta data for account {account}...")
    print(f"Mode: {period_type} | Range: {time_range['since']} to {time_range['until']}")

    response = requests.get(url, params=params)
    data = response.json()

    if "error" in data:
        print(f"Meta API error: {data['error']['message']}")
        return [], period_type
    if "data" not in data or len(data["data"]) == 0:
        print("No data returned for this date range.")
        return [], period_type

    print(f"Got {len(data['data'])} campaigns from Meta.")
    for row in data["data"][:3]:
        print(f"  - {row.get('campaign_name')} | Spend: {row.get('spend')} | Link Clicks: {row.get('inline_link_clicks')}")

    return data["data"], period_type

def pull_campaign_budgets(ad_account_id=None):
    """Fetch current budget settings for all campaigns — 2 API calls total.
    CBO campaigns carry budget themselves; ABO campaigns hold it on ad sets,
    where only ACTIVE ad sets are counted (paused ones can't spend)."""
    account = ad_account_id or META_AD_ACCOUNT_ID
    base = "https://graph.facebook.com/v19.0"

    # Call 1 — all campaigns
    camps = requests.get(f"{base}/act_{account}/campaigns", params={
        "access_token": META_ACCESS_TOKEN,
        "fields": "id,name,daily_budget,lifetime_budget,effective_status,start_time,stop_time",
        "limit": 200,
    }).json()
    if "error" in camps:
        print(f"Meta API error (campaigns): {camps['error']['message']}")
        return []

    # Call 2 — all ad sets in the account at once
    adsets = requests.get(f"{base}/act_{account}/adsets", params={
        "access_token": META_ACCESS_TOKEN,
        "fields": "campaign_id,daily_budget,lifetime_budget,effective_status",
        "limit": 500,  # if a client ever exceeds 500 ad sets, add paging via paging.next
    }).json()
    if "error" in adsets:
        print(f"Meta API error (adsets): {adsets['error']['message']}")
        return []

    # Sum ACTIVE ad-set budgets per campaign (Meta returns cents)
    adset_daily, adset_lifetime = {}, {}
    for a in adsets.get("data", []):
        if a.get("effective_status") != "ACTIVE":
            continue
        cid = a["campaign_id"]
        if a.get("daily_budget"):
            adset_daily[cid] = adset_daily.get(cid, 0) + int(a["daily_budget"])
        if a.get("lifetime_budget"):
            adset_lifetime[cid] = adset_lifetime.get(cid, 0) + int(a["lifetime_budget"])

    budgets = []
    for camp in camps.get("data", []):
        cid = camp["id"]
        entry = {
            "campaign_id": cid,
            "campaign_name": camp.get("name", ""),
            "daily_budget": None,
            "lifetime_budget": None,
            "budget_source": None,
            "start_time": camp.get("start_time"),
            "stop_time": camp.get("stop_time"),
        }
        if camp.get("daily_budget") or camp.get("lifetime_budget"):
            entry["budget_source"] = "campaign"          # CBO
            if camp.get("daily_budget"):
                entry["daily_budget"] = int(camp["daily_budget"]) / 100
            if camp.get("lifetime_budget"):
                entry["lifetime_budget"] = int(camp["lifetime_budget"]) / 100
        elif cid in adset_daily or cid in adset_lifetime:
            entry["budget_source"] = "adset_sum"         # ABO, active ad sets only
            if cid in adset_daily:
                entry["daily_budget"] = adset_daily[cid] / 100
            if cid in adset_lifetime:
                entry["lifetime_budget"] = adset_lifetime[cid] / 100
        budgets.append(entry)

    print(f"Fetched budgets for {len(budgets)} campaign(s) — 2 API calls.")
    return budgets


if __name__ == "__main__":
    pull_meta_campaigns()
# 