import csv, json, os, subprocess, time, urllib.parse
from datetime import datetime, timezone, timedelta

CSV_FILE = "hkjc_3markets_arb.csv"
HK_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc

HKJC_GET_URL = "https://info.cld.hkjc.com/graphql/base-get/"

QUERY_MATCH_LIST = "query matchList($startIndex:Int$endIndex:Int$startDate:String$endDate:String$matchIds:[String]$tournIds:[String]$fbOddsTypes:[FBOddsType]!$fbOddsTypesM:[FBOddsType]!$inplayOnly:Boolean$featuredMatchesOnly:Boolean$frontEndIds:[String]$earlySettlementOnly:Boolean$showAllMatch:Boolean){matches(startIndex:$startIndex endIndex:$endIndex startDate:$startDate endDate:$endDate matchIds:$matchIds tournIds:$tournIds fbOddsTypes:$fbOddsTypesM inplayOnly:$inplayOnly featuredMatchesOnly:$featuredMatchesOnly frontEndIds:$frontEndIds earlySettlementOnly:$earlySettlementOnly showAllMatch:$showAllMatch){id frontEndId matchDate kickOffTime status updateAt sequence esIndicatorEnabled homeTeam{id name_en name_ch}awayTeam{id name_en name_ch}tournament{id frontEndId nameProfileId isInteractiveServiceAvailable code name_en name_ch}isInteractiveServiceAvailable inplayDelay venue{code name_en name_ch}tvChannels{code name_en name_ch}liveEvents{id code}featureStartTime featureMatchSequence poolInfo{normalPools inplayPools sellingPools ntsInfo entInfo definedPools ngsInfo{str name_en name_ch instNo}agsInfo{str name_en name_ch}}runningResult{homeScore awayScore corner homeCorner awayCorner}runningResultExtra{homeScore awayScore corner homeCorner awayCorner}adminOperation{remark{typ}}foPools(fbOddsTypes:$fbOddsTypes){id status oddsType instNo inplay name_ch name_en updateAt expectedSuspendDateTime lines{lineId status condition main combinations{combId str status offerEarlySettlement currentOdds selections{selId str name_ch name_en}}}}}}"

QUERY_MATCH_RESULTS = "query matchResults($startDate:String$endDate:String$startIndex:Int$endIndex:Int$teamId:String){matchNumByDate(startDate:$startDate endDate:$endDate teamId:$teamId){total}matches:matchResult(startDate:$startDate endDate:$endDate startIndex:$startIndex endIndex:$endIndex teamId:$teamId){id status frontEndId matchDayOfWeek matchNumber matchDate kickOffTime sequence homeTeam{id name_en name_ch}awayTeam{id name_en name_ch}tournament{code name_en name_ch}results{homeResult awayResult ttlCornerResult resultConfirmType payoutConfirmed stageId resultType sequence}poolInfo{payoutRefundPools refundPools ntsInfo entInfo definedPools ngsInfo{str name_en name_ch instNo}agsInfo{str name_en name_ch}}}}"

FIELDNAMES = [
    "id", "fb", "league", "kickoff_hk", "home", "away", "last_updated_hk", "mins_to_ko",
    # 1. 主客和 (HAD)
    "had_h", "had_d", "had_a", "had_overround",
    # 2. 讓球盤 (HDC)
    "hdc_line", "hdc_h", "hdc_a", "hdc_overround",
    # 3. 讓球主客和 (HHA)
    "hha_line", "hha_h", "hha_d", "hha_a", "hha_overround",
    # 合成賠率與套利訊號
    "synth_home_plus_05", "synth_away_plus_05", "arb_signal",
    # 4. 自動扒賽果與三盤口結算
    "result_home", "result_away", "had_result", "hdc_result", "hha_result", "result_checked_hk"
]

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

def calc_overround(odds_list):
    try:
        vals = [float(x) for x in odds_list if x]
        if len(vals) != len(odds_list) or any(v <= 0 for v in vals):
            return ""
        return f"{round(sum(1.0 / v for v in vals) * 100, 2)}%"
    except Exception:
        return ""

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
                    rows_by_fb[fb] = r
                    ordered_fbs.append(fb)

    now_utc = datetime.now(UTC_TZ)
    now_hk_str = now_utc.astimezone(HK_TZ).strftime("%Y-%m-%d %H:%M:%S")

    # 1. 抓取開售中的三盤口賠率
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
            continue  # 開波後不再覆寫賽前最後賠率

        if fb not in rows_by_fb:
            row = {k: "" for k in FIELDNAMES}
            rows_by_fb[fb] = row
            ordered_fbs.append(fb)
        else:
            row = rows_by_fb[fb]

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

        # HAD
        if fb in had_map:
            for p in (had_map[fb].get("foPools") or []):
                if p.get("oddsType") == "HAD" and p.get("lines"):
                    combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (p["lines"][0].get("combinations") or []) if c.get("currentOdds")}
                    if all(k in combs for k in ("H", "D", "A")):
                        row["had_h"], row["had_d"], row["had_a"] = combs["H"], combs["D"], combs["A"]
                        row["had_overround"] = calc_overround([combs["H"], combs["D"], combs["A"]])

        # HDC
        if fb in hdc_map:
            for p in (hdc_map[fb].get("foPools") or []):
                if p.get("oddsType") == "HDC" and p.get("lines"):
                    ml = next((l for l in p["lines"] if l.get("main")), p["lines"][0])
                    combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (ml.get("combinations") or []) if c.get("currentOdds")}
                    if all(k in combs for k in ("H", "A")):
                        row["hdc_line"] = str(ml.get("condition") or "").strip()
                        row["hdc_h"], row["hdc_a"] = combs["H"], combs["A"]
                        row["hdc_overround"] = calc_overround([combs["H"], combs["A"]])

        # HHA
        if fb in hha_map:
            for p in (hha_map[fb].get("foPools") or []):
                if p.get("oddsType") == "HHA" and p.get("lines"):
                    ml = next((l for l in p["lines"] if l.get("main")), p["lines"][0])
                    combs = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (ml.get("combinations") or []) if c.get("currentOdds")}
                    if all(k in combs for k in ("H", "D", "A")):
                        row["hha_line"] = str(ml.get("condition") or "").strip()
                        row["hha_h"], row["hha_d"], row["hha_a"] = combs["H"], combs["D"], combs["A"]
                        row["hha_overround"] = calc_overround([combs["H"], combs["D"], combs["A"]])

        # 套利合成計算
        signals = []
        if row["had_h"] and row["had_d"] and row["had_a"]:
            sh05 = dutching_2way(row["had_h"], row["had_d"])
            sa05 = dutching_2way(row["had_a"], row["had_d"])
            row["synth_home_plus_05"] = str(sh05 or "")
            row["synth_away_plus_05"] = str(sa05 or "")

            if row["hdc_line"] == "+0.5" and row["hdc_h"] and sh05:
                diff = round(float(row["hdc_h"]) - sh05, 3)
                if diff >= 0.03:
                    signals.append(f"HDC_H+0.5_BETTER(+{diff})")
                elif diff <= -0.03:
                    signals.append(f"HAD_HD_SYNTH_BETTER(+{abs(diff)})")
            if row["hdc_line"] == "-0.5" and row["hdc_a"] and sa05:
                diff = round(float(row["hdc_a"]) - sa05, 3)
                if diff >= 0.03:
                    signals.append(f"HDC_A+0.5_BETTER(+{diff})")
                elif diff <= -0.03:
                    signals.append(f"HAD_AD_SYNTH_BETTER(+{abs(diff)})")
            if row["hdc_line"] == "-0.5" and row["hdc_h"]:
                diff = round(float(row["hdc_h"]) - float(row["had_h"]), 3)
                if diff >= 0.02:
                    signals.append(f"HDC_H-0.5_BETTER_THAN_HAD(+{diff})")
                elif diff <= -0.03:
                    signals.append(f"HAD_H_BETTER_THAN_HDC(+{abs(diff)})")
            if row["hdc_line"] == "+0.5" and row["hdc_a"]:
                diff = round(float(row["hdc_a"]) - float(row["had_a"]), 3)
                if diff >= 0.02:
                    signals.append(f"HDC_A-0.5_BETTER_THAN_HAD(+{diff})")
                elif diff <= -0.03:
                    signals.append(f"HAD_A_BETTER_THAN_HDC(+{abs(diff)})")
            if row["hha_line"] == "+1" and row["hha_h"] and sh05:
                diff = round(float(row["hha_h"]) - sh05, 3)
                if diff >= 0.02:
                    signals.append(f"HHA_H+1_BETTER(+{diff})")
            if row["hha_line"] == "-1" and row["hha_a"] and sa05:
                diff = round(float(row["hha_a"]) - sa05, 3)
                if diff >= 0.02:
                    signals.append(f"HHA_A-1_BETTER(+{diff})")

        row["arb_signal"] = "|".join(signals)
        updated += 1

    # 2. 自動查詢已完場賽果並結算三盤口勝負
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
                        r["result_home"] = str(h_sc)
                        r["result_away"] = str(a_sc)
                        r["had_result"] = "H" if h_sc > a_sc else ("A" if a_sc > h_sc else "D")
                        r["hdc_result"] = settle_hdc(r.get("hdc_line", ""), h_sc, a_sc)
                        r["hha_result"] = settle_hha(r.get("hha_line", ""), h_sc, a_sc)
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

    print(f"[{now_hk_str}] 3-Markets OK: HAD={len(had_map)}, HDC={len(hdc_map)}, HHA={len(hha_map)} | updated={updated}, settled={settled}")

if __name__ == "__main__":
    main()
