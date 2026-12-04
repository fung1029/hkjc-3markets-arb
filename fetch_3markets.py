import csv, json, os, subprocess, time, urllib.parse
from datetime import datetime, timezone, timedelta

CSV_FILE = "hkjc_3markets_arb.csv"
HK_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc

HKJC_GET_URL = "https://info.cld.hkjc.com/graphql/base-get/"

QUERY_MATCH_LIST = "query matchList($startIndex:Int$endIndex:Int$startDate:String$endDate:String$matchIds:[String]$tournIds:[String]$fbOddsTypes:[FBOddsType]!$fbOddsTypesM:[FBOddsType]!$inplayOnly:Boolean$featuredMatchesOnly:Boolean$frontEndIds:[String]$earlySettlementOnly:Boolean$showAllMatch:Boolean){matches(startIndex:$startIndex endIndex:$endIndex startDate:$startDate endDate:$endDate matchIds:$matchIds tournIds:$tournIds fbOddsTypes:$fbOddsTypesM inplayOnly:$inplayOnly featuredMatchesOnly:$featuredMatchesOnly frontEndIds:$frontEndIds earlySettlementOnly:$earlySettlementOnly showAllMatch:$showAllMatch){id frontEndId matchDate kickOffTime status updateAt sequence esIndicatorEnabled homeTeam{id name_en name_ch}awayTeam{id name_en name_ch}tournament{id frontEndId nameProfileId isInteractiveServiceAvailable code name_en name_ch}isInteractiveServiceAvailable inplayDelay venue{code name_en name_ch}tvChannels{code name_en name_ch}liveEvents{id code}featureStartTime featureMatchSequence poolInfo{normalPools inplayPools sellingPools ntsInfo entInfo definedPools ngsInfo{str name_en name_ch instNo}agsInfo{str name_en name_ch}}runningResult{homeScore awayScore corner homeCorner awayCorner}runningResultExtra{homeScore awayScore corner homeCorner awayCorner}adminOperation{remark{typ}}foPools(fbOddsTypes:$fbOddsTypes){id status oddsType instNo inplay name_ch name_en updateAt expectedSuspendDateTime lines{lineId status condition main combinations{combId str status offerEarlySettlement currentOdds selections{selId str name_ch name_en}}}}}}"

QUERY_MATCH_RESULTS = "query matchResults($startDate:String$endDate:String$startIndex:Int$endIndex:Int$teamId:String){matchNumByDate(startDate:$startDate endDate:$endDate teamId:$teamId){total}matches:matchResult(startDate:$startDate endDate:$endDate startIndex:$startIndex endIndex:$endIndex teamId:$teamId){id status frontEndId matchDayOfWeek matchNumber matchDate kickOffTime sequence homeTeam{id name_en name_ch}awayTeam{id name_en name_ch}tournament{code name_en name_ch}results{homeResult awayResult ttlCornerResult resultConfirmType payoutConfirmed stageId resultType sequence}poolInfo{payoutRefundPools refundPools ntsInfo entInfo definedPools ngsInfo{str name_en name_ch instNo}agsInfo{str name_en name_ch}}}}"

NODES = ["open", "within120", "within60", "within15"]

def build_fieldnames():
    cols = ["id", "fb", "league", "kickoff_hk", "home", "away", "last_updated_hk", "mins_to_ko"]
    for n in NODES:
        cols.extend([
            f"{n}_status", f"{n}_captured_hk",
            f"{n}_hdc_line", f"{n}_hdc_h", f"{n}_hdc_a",
            f"{n}_hha_line", f"{n}_hha_h", f"{n}_hha_d", f"{n}_hha_a",
        ])
    cols.extend([
        "result_home", "result_away", "hdc_result", "hha_result", "result_checked_hk"
    ])
    return cols

FIELDNAMES = build_fieldnames()

def get_gql(query, variables, retries=3):
    params = urllib.parse.urlencode({
        "query": query,
        "variables": json.dumps(variables, separators=(",", ":"))
    })
    url = f"{HKJC_GET_URL}?{params}"
    cmd = [
        "curl", "-sS", "--compressed", "--max-time", "25", url,
        "-H", "Accept: application/json",
        "-H", "Origin: https://bet.hkjc.com",
        "-H", "Referer: https://bet.hkjc.com/",
        "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    ]
    for attempt in range(retries):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            if not res.stdout.strip():
                raise ValueError("Empty body")
            return json.loads(res.stdout)
        except Exception as e:
            if attempt == retries - 1:
                return {"errors": [str(e)]}
            time.sleep(1.5)

def parse_iso(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC_TZ)
    except Exception:
        return None

def parse_hk_str(s):
    if not s:
        return None
    try:
        dt = datetime.strptime(s.strip(), "%Y-%m-%d %H:%M")
        return dt.replace(tzinfo=HK_TZ)
    except Exception:
        return None

def fetch_hdc_hha_only():
    """專抓讓球盤 (HDC) 與 讓球主客和 (HHA)，不重複抓 HAD"""
    odds_list = ["HDC", "EDC", "HHA", "EHH"]
    results = {}
    for start_idx in range(1, 601, 60):
        vars_ml = {
            "fbOddsTypes": odds_list,
            "fbOddsTypesM": odds_list,
            "inplayOnly": False,
            "featuredMatchesOnly": False,
            "startDate": None, "endDate": None, "tournIds": None, "matchIds": None,
            "tournId": None, "tournProfileId": None, "subType": None,
            "startIndex": start_idx, "endIndex": start_idx + 59,
            "frontEndIds": None, "earlySettlementOnly": False, "showAllMatch": False,
            "tday": None, "tIdList": None
        }
        data = get_gql(QUERY_MATCH_LIST, vars_ml)
        if not data or data.get("errors"):
            print(f"[HDC/HHA {start_idx}] API warning:", str(data.get("errors") if data else "No data")[:120])
            break
        batch = ((data.get("data") or {}).get("matches")) or []
        for m in batch:
            fb = (m.get("frontEndId") or "").strip()
            if fb:
                results[fb] = m
        if len(batch) < 60:
            break
    return results

def parse_hdc_hha_pools(pools_list):
    hdc_val, hha_val = None, None
    for p in (pools_list or []):
        ot = (p.get("oddsType") or "").upper()
        lines = p.get("lines") or []
        if not lines:
            continue
        ml = next((l for l in lines if l.get("main")), lines[0])
        combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (ml.get("combinations") or []) if c.get("currentOdds")}
        if ot == "HDC" and all(k in combs for k in ("H", "A")):
            hdc_val = (str(ml.get("condition") or "").strip(), combs["H"], combs["A"])
        elif ot == "HHA" and all(k in combs for k in ("H", "D", "A")):
            hha_val = (str(ml.get("condition") or "").strip(), combs["H"], combs["D"], combs["A"])
    return hdc_val, hha_val

def update_node_smart(row, prefix, captured_hk, hdc, hha, overwrite_all=False):
    """逐個盤口獨立寫入或補填：若某盤口較遲開出，自動補填該空位"""
    changed = False
    if hdc and (overwrite_all or not row.get(f"{prefix}_hdc_h")):
        row[f"{prefix}_hdc_line"], row[f"{prefix}_hdc_h"], row[f"{prefix}_hdc_a"] = hdc
        changed = True
    if hha and (overwrite_all or not row.get(f"{prefix}_hha_h")):
        row[f"{prefix}_hha_line"], row[f"{prefix}_hha_h"], row[f"{prefix}_hha_d"], row[f"{prefix}_hha_a"] = hha
        changed = True

    if changed or row.get(f"{prefix}_status") != "recorded":
        row[f"{prefix}_status"] = "recorded"
        row[f"{prefix}_captured_hk"] = captured_hk

def settle_hdc(line_str, h_sc, a_sc):
    if not line_str:
        return ""
    try:
        parts = [float(x) for x in line_str.replace("+", "").split("/")]
        avg_line = sum(parts) / len(parts)
        diff = (h_sc + avg_line) - a_sc
        if diff >= 0.5:
            return "H_WIN"
        elif diff == 0.25:
            return "H_HALF"
        elif diff == 0:
            return "PUSH"
        elif diff == -0.25:
            return "A_HALF"
        else:
            return "A_WIN"
    except Exception:
        return ""

def settle_hha(line_str, h_sc, a_sc):
    if not line_str:
        return ""
    try:
        hcap = float(line_str.replace("+", ""))
        adj_h = h_sc + hcap
        if adj_h > a_sc:
            return "H"
        elif adj_h < a_sc:
            return "A"
        else:
            return "D"
    except Exception:
        return ""

def main():
    rows_by_fb, ordered_fbs = {}, []
    if os.path.exists(CSV_FILE):
        with open(CSV_FILE, "r", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                fb = (r.get("fb") or "").strip()
                if fb:
                    rows_by_fb[fb] = {k: r.get(k, "") for k in FIELDNAMES}
                    ordered_fbs.append(fb)

    now_utc = datetime.now(UTC_TZ)
    now_hk_dt = now_utc.astimezone(HK_TZ)
    now_hk_str = now_hk_dt.strftime("%Y-%m-%d %H:%M:%S")

    # 1. 已過開賽時間且仍為 pending 的節點標記為 missed
    for fb, r_old in rows_by_fb.items():
        ko_old = parse_hk_str(r_old.get("kickoff_hk"))
        if ko_old and now_hk_dt > ko_old:
            for n in NODES:
                if r_old.get(f"{n}_status") == "pending":
                    r_old[f"{n}_status"] = "missed"

    # 2. 抓齊 HDC + HHA 兩大盤口
    matches_map = fetch_hdc_hha_only()
    updated = 0

    for fb in sorted(matches_map.keys()):
        base_m = matches_map[fb]
        ko_dt = parse_iso(base_m.get("kickOffTime"))
        if not ko_dt:
            continue
        mins_to_ko = round((ko_dt - now_utc).total_seconds() / 60.0, 1)

        if mins_to_ko < 0:
            if fb in rows_by_fb:
                for n in NODES:
                    if rows_by_fb[fb].get(f"{n}_status") == "pending":
                        rows_by_fb[fb][f"{n}_status"] = "missed"
            continue

        hdc_val, hha_val = parse_hdc_hha_pools(base_m.get("foPools"))
        if not (hdc_val or hha_val):
            continue

        if fb not in rows_by_fb:
            row = {k: "" for k in FIELDNAMES}
            for n in NODES:
                row[f"{n}_status"] = "pending"
            rows_by_fb[fb] = row
            ordered_fbs.append(fb)
        else:
            row = rows_by_fb[fb]
            for n in NODES:
                if not row.get(f"{n}_status"):
                    row[f"{n}_status"] = "pending"

        row.update({
            "id": str(base_m.get("id", "")),
            "fb": fb,
            "league": ((base_m.get("tournament") or {}).get("name_ch") or "").strip(),
            "kickoff_hk": ko_dt.astimezone(HK_TZ).strftime("%Y-%m-%d %H:%M"),
            "home": ((base_m.get("homeTeam") or {}).get("name_ch") or "").strip(),
            "away": ((base_m.get("awayTeam") or {}).get("name_ch") or "").strip(),
            "last_updated_hk": now_hk_str,
            "mins_to_ko": str(mins_to_ko),
        })

        # open 節點：允許後續補填較遲開出的盤口
        update_node_smart(row, "open", now_hk_str, hdc_val, hha_val, overwrite_all=False)

        # within120 (賽前 60~120 分鐘)
        if 60 < mins_to_ko <= 120:
            update_node_smart(row, "within120", now_hk_str, hdc_val, hha_val, overwrite_all=False)
        elif 0 < mins_to_ko <= 60 and row.get("within120_status") == "pending":
            update_node_smart(row, "within120", now_hk_str, hdc_val, hha_val, overwrite_all=False)

        # within60 (賽前 25~60 分鐘)
        if 25 < mins_to_ko <= 60:
            update_node_smart(row, "within60", now_hk_str, hdc_val, hha_val, overwrite_all=False)
        elif 0 < mins_to_ko <= 25 and row.get("within60_status") == "pending":
            update_node_smart(row, "within60", now_hk_str, hdc_val, hha_val, overwrite_all=False)

        # within15 (賽前 25 分鐘內持續刷新最新臨場最後賠率)
        if 0 < mins_to_ko <= 25:
            update_node_smart(row, "within15", now_hk_str, hdc_val, hha_val, overwrite_all=True)

        updated += 1

    # 3. 查詢過去 4 天所有已完場賽果並結算 HDC 與 HHA
    settled = 0
    try:
        start_d = (now_hk_dt - timedelta(days=4)).strftime("%Y-%m-%d")
        end_d = now_hk_dt.strftime("%Y-%m-%d")
        res_vars = {
            "startDate": start_d,
            "endDate": end_d,
            "startIndex": 1,
            "endIndex": 150,
            "teamId": None
        }
        res_data = get_gql(QUERY_MATCH_RESULTS, res_vars)
        if not res_data or res_data.get("errors"):
            res_data = get_gql(QUERY_MATCH_RESULTS, {"variables": {"startDate": None, "endDate": None, "startIndex": None, "endIndex": None, "teamId": None}})

        for mr in (((res_data.get("data") or {}).get("matches")) or []):
            fb = (mr.get("frontEndId") or "").strip()
            if fb not in rows_by_fb:
                continue
            r = rows_by_fb[fb]
            if r.get("result_home") and r.get("result_away"):
                continue
            for r_item in (mr.get("results") or []):
                if r_item.get("stageId") == 5 or r_item.get("resultType") in ("FT", "90MIN", None):
                    if r_item.get("homeResult") is not None and r_item.get("awayResult") is not None:
                        h_sc, a_sc = int(r_item["homeResult"]), int(r_item["awayResult"])
                        ref_hdc_line = next((r.get(f"{n}_hdc_line") for n in ("within15", "within60", "within120", "open") if r.get(f"{n}_hdc_line")), "")
                        ref_hha_line = next((r.get(f"{n}_hha_line") for n in ("within15", "within60", "within120", "open") if r.get(f"{n}_hha_line")), "")
                        r["result_home"] = str(h_sc)
                        r["result_away"] = str(a_sc)
                        r["hdc_result"] = settle_hdc(ref_hdc_line, h_sc, a_sc)
                        r["hha_result"] = settle_hha(ref_hha_line, h_sc, a_sc)
                        r["result_checked_hk"] = now_hk_str
                        settled += 1
                        break
    except Exception as e:
        print("Results note:", e)

    with open(CSV_FILE, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for fb in ordered_fbs:
            writer.writerow({k: rows_by_fb[fb].get(k, "") for k in FIELDNAMES})

    print(f"[{now_hk_str}] HDC & HHA Only OK: fetched={len(matches_map)}, updated={updated}, settled={settled}")

if __name__ == "__main__":
    main()
