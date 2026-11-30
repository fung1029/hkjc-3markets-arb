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
            f"{n}_had_h", f"{n}_had_d", f"{n}_had_a",
            f"{n}_hdc_line", f"{n}_hdc_h", f"{n}_hdc_a",
            f"{n}_hha_line", f"{n}_hha_h", f"{n}_hha_d", f"{n}_hha_a",
            f"{n}_arb_signal"
        ])
    cols.extend([
        "result_home", "result_away", "had_result", "hdc_result", "hha_result", "result_checked_hk"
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

def fetch_pool_paired(odds_list):
    results = {}
    for start_idx in (1, 61, 121, 181, 241):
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
            print(f"[{odds_list}] API warning:", data.get("errors") if data else "No data")
            break
        batch = ((data.get("data") or {}).get("matches")) or []
        for m in batch:
            fb = (m.get("frontEndId") or "").strip()
            if fb:
                results[fb] = m
        if len(batch) < 60:
            break
    return results

def dutching_2way(o1, o2):
    try:
        o1, o2 = float(o1), float(o2)
        if o1 <= 1.0 or o2 <= 1.0:
            return None
        return round(1.0 / (1.0 / o1 + 1.0 / o2), 4)
    except Exception:
        return None

def calc_arb_signals(had, hdc, hha):
    signals = []
    if not had:
        return ""
    had_h, had_d, had_a = had
    sh05 = dutching_2way(had_h, had_d)
    sa05 = dutching_2way(had_a, had_d)

    if hdc:
        hdc_line, hdc_h, hdc_a = hdc
        if hdc_line == "+0.5" and sh05:
            diff = round(float(hdc_h) - sh05, 3)
            if diff >= 0.03:
                signals.append(f"HDC_H+0.5_BETTER(+{diff})")
            elif diff <= -0.03:
                signals.append(f"HAD_HD_SYNTH_BETTER(+{abs(diff)})")
        if hdc_line == "-0.5" and sa05:
            diff = round(float(hdc_a) - sa05, 3)
            if diff >= 0.03:
                signals.append(f"HDC_A+0.5_BETTER(+{diff})")
            elif diff <= -0.03:
                signals.append(f"HAD_AD_SYNTH_BETTER(+{abs(diff)})")
        if hdc_line == "-0.5":
            diff = round(float(hdc_h) - float(had_h), 3)
            if diff >= 0.02:
                signals.append(f"HDC_H-0.5_BETTER_THAN_HAD(+{diff})")
            elif diff <= -0.03:
                signals.append(f"HAD_H_BETTER_THAN_HDC(+{abs(diff)})")
        if hdc_line == "+0.5":
            diff = round(float(hdc_a) - float(had_a), 3)
            if diff >= 0.02:
                signals.append(f"HDC_A-0.5_BETTER_THAN_HAD(+{diff})")
            elif diff <= -0.03:
                signals.append(f"HAD_A_BETTER_THAN_HDC(+{abs(diff)})")

    if hha:
        hha_line, hha_h, hha_d, hha_a = hha
        if hha_line == "+1" and sh05:
            diff = round(float(hha_h) - sh05, 3)
            if diff >= 0.02:
                signals.append(f"HHA_H+1_BETTER(+{diff})")
            elif diff <= -0.04:
                signals.append(f"HAD_HD_BETTER_THAN_HHA(+{abs(diff)})")
        if hha_line == "-1" and sa05:
            diff = round(float(hha_a) - sa05, 3)
            if diff >= 0.02:
                signals.append(f"HHA_A-1_BETTER(+{diff})")
            elif diff <= -0.04:
                signals.append(f"HAD_AD_BETTER_THAN_HHA(+{abs(diff)})")

    return "|".join(signals)

def write_node(row, prefix, captured_hk, had, hdc, hha):
    row[f"{prefix}_status"] = "recorded"
    row[f"{prefix}_captured_hk"] = captured_hk
    if had:
        row[f"{prefix}_had_h"], row[f"{prefix}_had_d"], row[f"{prefix}_had_a"] = had
    if hdc:
        row[f"{prefix}_hdc_line"], row[f"{prefix}_hdc_h"], row[f"{prefix}_hdc_a"] = hdc
    if hha:
        row[f"{prefix}_hha_line"], row[f"{prefix}_hha_h"], row[f"{prefix}_hha_d"], row[f"{prefix}_hha_a"] = hha
    row[f"{prefix}_arb_signal"] = calc_arb_signals(had, hdc, hha)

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
            reader = csv.DictReader(f)
            # 若舊表頭無節點欄位，自動平滑升級保留賽事基本資料
            for r in reader:
                fb = (r.get("fb") or "").strip()
                if fb:
                    upgraded = {k: r.get(k, "") for k in FIELDNAMES}
                    rows_by_fb[fb] = upgraded
                    ordered_fbs.append(fb)

    now_utc = datetime.now(UTC_TZ)
    now_hk_str = now_utc.astimezone(HK_TZ).strftime("%Y-%m-%d %H:%M:%S")

    # 1. 抓取三盤口賠率
    had_map = fetch_pool_paired(["HAD", "EHA"])
    time.sleep(0.2)
    hdc_map = fetch_pool_paired(["HDC", "EDC"])
    time.sleep(0.2)
    hha_map = fetch_pool_paired(["HHA", "EHH"])

    all_fbs = sorted(set(had_map.keys()) | set(hdc_map.keys()) | set(hha_map.keys()))
    updated = 0

    for fb in all_fbs:
        base_m = had_map.get(fb) or hdc_map.get(fb) or hha_map.get(fb)
        ko_dt = parse_iso(base_m.get("kickOffTime"))
        if not ko_dt:
            continue
        mins_to_ko = round((ko_dt - now_utc).total_seconds() / 60.0, 1)
        if mins_to_ko < 0:
            continue

        # 解析 HAD
        had_val = None
        if fb in had_map:
            for p in (had_map[fb].get("foPools") or []):
                if p.get("oddsType") == "HAD" and p.get("lines"):
                    combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (p["lines"][0].get("combinations") or []) if c.get("currentOdds")}
                    if all(k in combs for k in ("H", "D", "A")):
                        had_val = (combs["H"], combs["D"], combs["A"])

        # 解析 HDC
        hdc_val = None
        if fb in hdc_map:
            for p in (hdc_map[fb].get("foPools") or []):
                if p.get("oddsType") == "HDC" and p.get("lines"):
                    ml = next((l for l in p["lines"] if l.get("main")), p["lines"][0])
                    combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (ml.get("combinations") or []) if c.get("currentOdds")}
                    if all(k in combs for k in ("H", "A")):
                        hdc_val = (str(ml.get("condition") or "").strip(), combs["H"], combs["A"])

        # 解析 HHA
        hha_val = None
        if fb in hha_map:
            for p in (hha_map[fb].get("foPools") or []):
                if p.get("oddsType") == "HHA" and p.get("lines"):
                    ml = next((l for l in p["lines"] if l.get("main")), p["lines"][0])
                    combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (ml.get("combinations") or []) if c.get("currentOdds")}
                    if all(k in combs for k in ("H", "D", "A")):
                        hha_val = (str(ml.get("condition") or "").strip(), combs["H"], combs["D"], combs["A"])

        if not (had_val or hdc_val or hha_val):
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

        # 四大時間節點鎖定邏輯
        # 1. open (開盤)
        if row.get("open_status") != "recorded":
            write_node(row, "open", now_hk_str, had_val, hdc_val, hha_val)

        # 2. within120 (賽前 2 小時內)
        if row.get("within120_status") != "recorded" and 0 < mins_to_ko <= 120:
            write_node(row, "within120", now_hk_str, had_val, hdc_val, hha_val)

        # 3. within60 (賽前 1 小時內)
        if row.get("within60_status") != "recorded" and 0 < mins_to_ko <= 60:
            write_node(row, "within60", now_hk_str, had_val, hdc_val, hha_val)

        # 4. within15 (賽前 15 分鐘內)
        if row.get("within15_status") != "recorded" and 0 < mins_to_ko <= 18:
            write_node(row, "within15", now_hk_str, had_val, hdc_val, hha_val)

        updated += 1

    # 2. 自動查詢已完場賽果並以最新有效節點盤口線結算
    settled = 0
    try:
        res_vars = {"variables": {"startDate": None, "endDate": None, "startIndex": None, "endIndex": None, "teamId": None}}
        res_data = get_gql(QUERY_MATCH_RESULTS, res_vars)
        for mr in (((res_data.get("data") or {}).get("matches")) or []):
            fb = (mr.get("frontEndId") or "").strip()
            if fb not in rows_by_fb or rows_by_fb[fb].get("had_result"):
                continue
            for r_item in (mr.get("results") or []):
                if r_item.get("stageId") == 5 or r_item.get("resultType") in ("FT", "90MIN", None):
                    if r_item.get("homeResult") is not None and r_item.get("awayResult") is not None:
                        h_sc, a_sc = int(r_item["homeResult"]), int(r_item["awayResult"])
                        r = rows_by_fb[fb]
                        # 取最接近開賽已記錄嘅盤口線作結算參考
                        ref_hdc_line = next((r.get(f"{n}_hdc_line") for n in ("within15", "within60", "within120", "open") if r.get(f"{n}_hdc_line")), "")
                        ref_hha_line = next((r.get(f"{n}_hha_line") for n in ("within15", "within60", "within120", "open") if r.get(f"{n}_hha_line")), "")
                        r["result_home"] = str(h_sc)
                        r["result_away"] = str(a_sc)
                        r["had_result"] = "H" if h_sc > a_sc else ("A" if a_sc > h_sc else "D")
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

    print(f"[{now_hk_str}] 4-Node 3-Markets OK: HAD={len(had_map)}, HDC={len(hdc_map)}, HHA={len(hha_map)} | updated={updated}, settled={settled}")

if __name__ == "__main__":
    main()
